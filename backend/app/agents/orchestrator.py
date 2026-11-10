"""编排器：Agent 执行 + 领域事件总线（多 Agent 协作的核心）。"""
from __future__ import annotations

import re
import time

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Agent, AgentRun, Event
from . import decision as dec
from . import llm
from . import memory as mem
from .context import build_context
from .engine import RULE_ENGINE, generate
from .registry import EVENT_SUBSCRIBERS


def emit_event(
    db: Session,
    event_type: str,
    title: str,
    source: str = "system",
    payload: dict | None = None,
) -> Event:
    event = Event(type=event_type, source=source, title=title, payload=payload or {})
    db.add(event)
    db.commit()
    db.refresh(event)
    return event


def _summarize(text: str, limit: int = 220) -> str:
    """从 Agent 输出里抽取一条可记忆的结论，顺手清掉 Markdown 装饰。"""
    for line in text.splitlines():
        clean = line.strip().lstrip("#>-* ").strip()
        if len(clean) >= 12 and not clean.startswith("|"):
            # 记忆是纯文本，不该带 **粗体**、`代码`、[链接](url) 这些记号
            clean = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", clean)
            clean = clean.replace("**", "").replace("__", "").replace("`", "")
            clean = re.sub(r"\s{2,}", " ", clean).strip()
            return clean[:limit]
    return text[:limit]


def _log_sort(db: Session, ctx: dict, engine: str, run_id: int) -> None:
    """把「今日先做哪个」的排序依据落成决策日志。

    只给 day.start（早报）记，普通对话不记——不然一天能刷出十几条。
    依据必须是能直接读的短句，别把整个任务对象塞进去。
    """
    todo = ctx["tasks_todo"]
    if not todo:
        dec.log(
            db,
            "sort",
            "今日排序：待办已清空，建议做重要不紧急的事",
            ["待办列表为空，没有需要排优先级的事项", "空档期适合补长期目标的最小切片"],
            {"todo_count": 0, "overdue": 0},
            0.55,
            engine,
            "planner",
            "agent_run",
            run_id,
        )
        return

    rationale: list[str] = []
    for t in todo[:5]:
        if t["overdue"]:
            rationale.append(f"《{t['title']}》已逾期，先清偿避免心理负债累积")
        elif t["priority"] == 1:
            rationale.append(f"《{t['title']}》是 P1，今天不推进会阻塞后续任务")
        elif t["priority"] == 2:
            rationale.append(f"《{t['title']}》重要但不紧急，放精力高峰做能少返工")
        else:
            rationale.append(f"《{t['title']}》优先级低，放精力次高峰处理")

    head = todo[0]
    why = "逾期" if head["overdue"] else f"P{head['priority']}"
    dec.log(
        db,
        "sort",
        f"今日排序：{len(todo)} 项待办，先做《{head['title']}》（{why}）",
        rationale,
        {
            "todo_count": len(todo),
            "overdue": ctx["overdue_count"],
            "p1_count": sum(1 for t in todo if t["priority"] == 1),
            "streak": ctx["streak"],
        },
        0.7 if head["overdue"] or head["priority"] == 1 else 0.6,
        engine,
        "planner",
        "agent_run",
        run_id,
    )


# 这些触发源产出的都是「此刻的状态播报」，不是「关于我的长期事实」。
# 条件触发每跑一次措辞就变一点，内容去重拦不住，`looks_durable` 也拦不住
# （它确实在说用户的目标）——结果十次触发堆十条几乎一样的话，
# 把记忆健康分从 98 压到 75，还造出三十多组误报矛盾。所以直接按触发源拒掉。
NO_MEMORY_TRIGGERS = frozenset({"trigger.fired", "day.start", "weekly.review", "habit.missed"})


def run_agent(
    db: Session,
    code: str,
    message: str = "",
    trigger: str = "manual",
    use_llm: bool = True,
    remember: bool = True,
) -> AgentRun:
    agent = db.scalar(select(Agent).where(Agent.code == code))
    if agent is None:
        raise ValueError(f"Agent 不存在: {code}")

    remember = remember and trigger not in NO_MEMORY_TRIGGERS

    started = time.perf_counter()
    ctx = build_context(db, message)
    if use_llm:
        text, engine = generate(code, ctx, message)
    else:
        rule = RULE_ENGINE.get(code)
        text = rule(ctx) if rule else "该 Agent 暂未实现推理逻辑。"
        engine = "rule"
    latency = int((time.perf_counter() - started) * 1000)

    actions = {
        "tasks_considered": len(ctx["tasks_todo"]),
        "habits_considered": len(ctx["habits"]),
        "goals_considered": len(ctx["goals"]),
        "streak": ctx["streak"],
    }

    run = AgentRun(
        agent_code=code,
        trigger_event=trigger,
        input_summary=(message or f"{trigger} · {ctx['today']} 数据快照")[:250],
        output_text=text,
        actions=actions,
        status="success",
        engine=engine,
        latency_ms=latency,
    )
    llm.apply_usage(run)
    db.add(run)

    agent.total_runs += 1
    if remember:
        # 走 mem.remember 而不是直接 db.add：事件触发和主动推送每次都会跑，
        # 直接 add 会让同一句结论在库里堆成十几条（之前就发生过）。
        summary = _summarize(text).strip()
        # 再加一道闸：日报 / 周报 / 作战地图这些一次性产出不算长期事实。
        # 之前 141 条记忆里 76 条是这类噪声，每次对话注入的都是它们。
        if mem.looks_durable(summary):
            mem.remember(
                db,
                code,
                summary,
                scope=mem.AGENT,
                importance=0.6 if trigger != "manual" else 0.75,
                kind="insight" if trigger != "manual" else "fact",
            )
    db.commit()
    db.refresh(run)

    # 排序决策留档。放在 commit 之后，避免决策日志写入失败影响主流程
    if code == "planner" and trigger == "day.start":
        _log_sort(db, ctx, engine, run.id)

    return run


def dispatch(db: Session, event_type: str, title: str, payload: dict | None = None) -> list[AgentRun]:
    """发布事件 → 通知订阅该事件的 Agent 自动响应（规则引擎，秒级）。"""
    emit_event(db, event_type, title, source=payload.get("source", "system") if payload else "system", payload=payload)
    runs: list[AgentRun] = []
    for code in EVENT_SUBSCRIBERS.get(event_type, []):
        try:
            runs.append(run_agent(db, code, trigger=event_type, use_llm=False))
        except Exception:
            continue
    return runs
