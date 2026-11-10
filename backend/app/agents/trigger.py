"""条件触发：指标过线才开口。

内置的三条主动推送（早报 / 习惯提醒 / 周报）都是「到点就说话」，
说不出「你已经连续 4 天没运动了」这种话——因为时间点和状态无关。
这里把触发条件从时钟换成指标：

    指标算出来 → 和阈值比较 → 过线且过了冷却期 → 才让 Agent 开口

三个设计取舍：

1. **指标必须可解释**。每个评估器除了返回值，还要给一句话说明和具体样本
   （哪几个任务逾期了、哪个习惯几天没打卡）。只说「你有 3 个逾期任务」
   用户还得自己去翻，说了「《写完周报》逾期 5 天」他立刻知道该动哪个。
2. **数据不足时不触发**，而不是当成 0。刚建库时「平均情绪 0 分」会误报
   一条「你最近情绪很低落」，比不推送更糟。
3. **一次心跳最多触发 2 条**。8 条规则同时过线时刷 8 条通知，
   用户会直接把这个功能关掉。
"""
from __future__ import annotations

import operator
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Decision, Goal, Habit, HabitLog, Journal, Task, Trigger
from .decision import next_review_at
from .orchestrator import run_agent
from .proactive import push

MAX_FIRE_PER_TICK = 2

OPS = {
    ">=": operator.ge,
    "<=": operator.le,
    "==": operator.eq,
    ">": operator.gt,
    "<": operator.lt,
}

# 指标元数据：给前端下拉用，也给「这条规则在监控什么」提供人话说明
METRICS: dict[str, dict] = {
    "habit_gap": {
        "label": "习惯断签天数",
        "unit": "天",
        "hint": "某个习惯距上次打卡过了多少天",
        "default": {"op": ">=", "threshold": 3},
    },
    "overdue_tasks": {
        "label": "逾期任务数",
        "unit": "个",
        "hint": "到期日已过但还没完成的任务数量",
        "default": {"op": ">=", "threshold": 3},
    },
    "goal_stalled": {
        "label": "停滞目标数",
        "unit": "个",
        "hint": "还有未完成任务、但窗口内一个都没推进的目标",
        "default": {"op": ">=", "threshold": 1},
    },
    "mood_low": {
        "label": "平均情绪分",
        "unit": "分",
        "hint": "窗口内日记的平均情绪（1-5，越低越差）",
        "default": {"op": "<=", "threshold": 2},
    },
    "energy_low": {
        "label": "平均精力分",
        "unit": "分",
        "hint": "窗口内日记的平均精力（1-5）",
        "default": {"op": "<=", "threshold": 2},
    },
    "no_journal": {
        "label": "未记录天数",
        "unit": "天",
        "hint": "距上一篇日记过了多少天",
        "default": {"op": ">=", "threshold": 5},
    },
    "done_rate": {
        "label": "任务完成率",
        "unit": "%",
        "hint": "窗口内完成数 ÷ 有动作的任务数",
        "default": {"op": "<=", "threshold": 40},
    },
    "streak_broken": {
        "label": "断签习惯数",
        "unit": "个",
        "hint": "有连续记录但今天还没打卡的习惯",
        "default": {"op": ">=", "threshold": 2},
    },
}

ADVICE = {
    "habit_gap": "把目标砍到原量的一半，今天先做一次就算不断链。恢复动作比恢复强度重要。",
    "overdue_tasks": "先挑最旧的那一个，要么 15 分钟内做掉，要么改到期日——挂着的任务比做完的任务更耗精力。",
    "goal_stalled": "给这个目标排一个 20 分钟的最小动作，今天推一步。停滞超过两周的目标要考虑是不是该放弃。",
    "mood_low": "今天别排满，留一段空白。情绪低的时候判断力会下降，不适合做重要决策。",
    "energy_low": "检查睡眠和运动量，这两个是精力的上游。今天优先做低耗能的事。",
    "no_journal": "写三行就行：今天做了什么、感觉如何、明天第一件事。记录断掉后，复盘就没有素材了。",
    "done_rate": "完成率低通常不是执行力问题，是排得太多。今天只留 3 件事，做完再加。",
    "streak_broken": "趁还没到睡前，挑最容易的一个先打卡。保住一个连续记录比全部保住更现实。",
}


@dataclass
class Eval:
    """一次指标评估的结果。

    `ok=False` 表示数据不足，此时不参与比较——把「没有数据」当成 0
    会造出「你最近情绪很低落」这种纯误报。
    """

    metric: str
    value: float = 0.0
    unit: str = ""
    detail: str = ""
    samples: list[str] = field(default_factory=list)
    ok: bool = True


# ---------------------------------------------------------------- 指标评估器


def _habit_gap(db: Session, rule: Trigger) -> Eval:
    habits = list(db.scalars(select(Habit)).all())
    if rule.target:
        key = rule.target.strip()
        habits = [h for h in habits if key in h.name or h.name in key]
    if not habits:
        return Eval("habit_gap", ok=False, detail=f"没找到名为「{rule.target}」的习惯")

    today = date.today()
    worst: tuple[int, Habit] | None = None
    for h in habits:
        base = h.last_checkin or (h.created_at.date() if h.created_at else today)
        gap = (today - base).days
        if worst is None or gap > worst[0]:
            worst = (gap, h)

    gap, habit = worst  # type: ignore[misc]
    last = habit.last_checkin.isoformat() if habit.last_checkin else "从未"
    return Eval(
        "habit_gap",
        float(gap),
        "天",
        f"「{habit.name}」已经 {gap} 天没打卡",
        [f"{habit.name} · 当前连续 {habit.streak} 天 · 上次打卡 {last}"],
    )


def _overdue_tasks(db: Session, rule: Trigger) -> Eval:
    today = date.today()
    rows = list(
        db.scalars(
            select(Task)
            .where(Task.due_date.is_not(None), Task.due_date < today, Task.status != "done")
            .order_by(Task.due_date.asc())
            .limit(20)
        ).all()
    )
    samples = [f"{t.title}（逾期 {(today - t.due_date).days} 天）" for t in rows[:5] if t.due_date]
    detail = f"{len(rows)} 个任务已过截止日还没完成" if rows else "没有逾期任务"
    return Eval("overdue_tasks", float(len(rows)), "个", detail, samples)


def _goal_stalled(db: Session, rule: Trigger) -> Eval:
    since = datetime.now() - timedelta(days=max(1, rule.window_days))
    goals = list(db.scalars(select(Goal).where(Goal.progress < 100)).all())
    stalled: list[tuple[Goal, int]] = []
    for g in goals:
        open_count = db.scalar(
            select(func.count(Task.id)).where(Task.goal_id == g.id, Task.status != "done")
        ) or 0
        if not open_count:
            continue
        recent = db.scalar(
            select(func.count(Task.id)).where(
                Task.goal_id == g.id,
                Task.status == "done",
                Task.completed_at >= since,
            )
        ) or 0
        if not recent:
            stalled.append((g, int(open_count)))

    samples = [f"{g.title} · 进度 {g.progress}% · 挂着 {n} 个任务没动" for g, n in stalled[:4]]
    detail = (
        f"{len(stalled)} 个目标在最近 {rule.window_days} 天里一步没推进" if stalled else "目标都在推进"
    )
    return Eval("goal_stalled", float(len(stalled)), "个", detail, samples)


def _journal_avg(db: Session, rule: Trigger, column) -> Eval:  # noqa: ANN001
    since = datetime.now() - timedelta(days=max(1, rule.window_days))
    avg = db.scalar(select(func.avg(column)).where(Journal.created_at >= since))
    name = "mood_low" if column is Journal.mood else "energy_low"
    label = "情绪" if column is Journal.mood else "精力"
    if avg is None:
        return Eval(name, ok=False, detail=f"最近 {rule.window_days} 天没有日记，无法判断{label}")

    rows = list(
        db.scalars(
            select(Journal)
            .where(Journal.created_at >= since)
            .order_by(Journal.created_at.desc())
            .limit(4)
        ).all()
    )
    samples = []
    for j in rows:
        when = j.created_at.strftime("%m-%d") if j.created_at else "--"
        head = (j.title or j.content[:16]).strip()
        samples.append(f"{when} · {label} {getattr(j, column.key)}/5 · {head}")
    return Eval(
        name,
        round(float(avg), 1),
        "分",
        f"最近 {rule.window_days} 天平均{label} {float(avg):.1f} 分（共 {len(rows)} 篇日记）",
        samples,
    )


def _no_journal(db: Session, rule: Trigger) -> Eval:
    last = db.scalar(select(func.max(Journal.created_at)))
    if last is None:
        return Eval("no_journal", 999, "天", "还没有任何日记记录", ["从第一篇开始：今天做了什么"])
    gap = (datetime.now() - last).days
    return Eval(
        "no_journal",
        float(gap),
        "天",
        f"距上一篇日记已经 {gap} 天",
        [f"最后一篇写于 {last.strftime('%Y-%m-%d %H:%M')}"],
    )


def _done_rate(db: Session, rule: Trigger) -> Eval:
    since = datetime.now() - timedelta(days=max(1, rule.window_days))
    total = db.scalar(
        select(func.count(Task.id)).where(
            (Task.created_at >= since) | ((Task.completed_at.is_not(None)) & (Task.completed_at >= since))
        )
    ) or 0
    if not total:
        return Eval("done_rate", ok=False, detail=f"最近 {rule.window_days} 天没有任务，无法计算完成率")

    done = db.scalar(
        select(func.count(Task.id)).where(Task.status == "done", Task.completed_at >= since)
    ) or 0
    rate = round(done / total * 100, 1)
    pending = list(
        db.scalars(
            select(Task)
            .where(Task.status != "done")
            .order_by(Task.priority.asc(), Task.id.desc())
            .limit(4)
        ).all()
    )
    samples = [f"未完成：{t.title}（P{t.priority}）" for t in pending]
    return Eval(
        "done_rate",
        rate,
        "%",
        f"最近 {rule.window_days} 天完成 {done}/{total}，完成率 {rate}%",
        samples,
    )


def _streak_broken(db: Session, rule: Trigger) -> Eval:
    today = date.today()
    checked = set(db.scalars(select(HabitLog.habit_id).where(HabitLog.checkin_date == today)).all())
    broken = [h for h in db.scalars(select(Habit)).all() if h.streak > 0 and h.id not in checked]
    samples = [f"{h.name} · 连续 {h.streak} 天记录今天可能断" for h in broken[:5]]
    detail = f"{len(broken)} 个习惯今天还没打卡" if broken else "今天该打卡的都打了"
    return Eval("streak_broken", float(len(broken)), "个", detail, samples)


EVALUATORS = {
    "habit_gap": _habit_gap,
    "overdue_tasks": _overdue_tasks,
    "goal_stalled": _goal_stalled,
    "mood_low": lambda db, rule: _journal_avg(db, rule, Journal.mood),
    "energy_low": lambda db, rule: _journal_avg(db, rule, Journal.energy),
    "no_journal": _no_journal,
    "done_rate": _done_rate,
    "streak_broken": _streak_broken,
}


# ---------------------------------------------------------------- 评估与触发


def specs_of(rule: Trigger) -> list[dict]:
    """把规则摊平成条件列表。

    单条件规则存在 `metric/op/threshold` 三个字段里，组合规则存在 `conditions` 数组里。
    这里统一成同一种结构，评估器不用关心规则是哪种形态。
    """
    if rule.conditions:
        return [dict(c) for c in rule.conditions if c.get("metric")]
    return [
        {
            "metric": rule.metric,
            "op": rule.op,
            "threshold": rule.threshold,
            "window_days": rule.window_days,
            "target": rule.target,
        }
    ]


def _eval_one(db: Session, spec: dict) -> dict:
    """算一条条件。评估器只认 target / window_days，所以这里造一个轻量壳传进去。"""
    metric = spec.get("metric", "")
    meta = METRICS.get(metric, {"label": metric, "unit": ""})
    op = spec.get("op", ">=")
    threshold = float(spec.get("threshold", 0))
    base = {
        "metric": metric,
        "label": meta.get("label", metric),
        "value": None,
        "unit": meta.get("unit", ""),
        "threshold": threshold,
        "op": op,
        "hit": False,
        "detail": "",
        "samples": [],
        "comparable": False,
        "advice": ADVICE.get(metric, ""),
    }

    fn = EVALUATORS.get(metric)
    if fn is None:
        return {**base, "detail": f"未知指标 {metric}"}

    shell = SimpleNamespace(
        metric=metric,
        op=op,
        threshold=threshold,
        window_days=int(spec.get("window_days") or 7),
        target=spec.get("target") or "",
    )
    try:
        result = fn(db, shell)
    except Exception as exc:  # noqa: BLE001
        return {**base, "detail": f"指标计算失败：{exc}"}

    cmp = OPS.get(op, operator.ge)
    return {
        **base,
        "value": result.value,
        "unit": result.unit or base["unit"],
        "hit": bool(result.ok and cmp(result.value, threshold)),
        "detail": result.detail,
        "samples": result.samples,
        "comparable": result.ok,
    }


def _join_conditions(parts: list[dict], logic: str) -> tuple[bool, str]:
    """按 and / or 组合，返回 (是否命中, 人话说明)。

    and 下有一条算不出来就判「不命中」——缺数据不等于满足条件，
    宁可少推一次，也不能因为「没数据」就打扰用户。
    or 下算不出来的那条直接跳过，只要有一条明确过线就推。
    """
    comparable = [p for p in parts if p["comparable"]]
    hit_parts = [p for p in comparable if p["hit"]]
    total = len(parts)

    if not comparable:
        return False, f"{total} 条条件都算不出来（数据不足），这次先不判断"

    if logic == "or":
        if not hit_parts:
            return False, f"{total} 条条件里一条都没满足"
        names = "、".join(p["detail"] for p in hit_parts[:3])
        return True, f"命中 {len(hit_parts)}/{total} 条：{names}"

    # and
    if len(comparable) < total:
        missing = total - len(comparable)
        return False, f"{missing} 条条件数据不足，按「全部满足」的规则不触发"
    if len(hit_parts) == total:
        names = "；".join(p["detail"] for p in parts[:3])
        return True, f"{total} 条条件同时满足：{names}"
    if hit_parts:
        names = "、".join(p["label"] for p in hit_parts)
        return False, f"{total} 条条件里只满足 {len(hit_parts)} 条（{names}），差一条就不推"
    return False, f"{total} 条条件一条都没满足"


def evaluate(db: Session, rule: Trigger) -> dict:
    """算一次规则并和阈值比较。不写任何数据，试运行接口也走这里。"""
    specs = specs_of(rule)
    parts = [_eval_one(db, spec) for spec in specs]
    logic = rule.logic if rule.logic in ("and", "or") else "and"

    if len(parts) == 1:
        only = parts[0]
        return {**only, "combo": False, "logic": logic, "parts": parts}

    hit, detail = _join_conditions(parts, logic)
    samples: list[str] = []
    for p in parts:
        for item in p["samples"][:2]:
            samples.append(f"[{p['label']}] {item}")

    advices = [p["advice"] for p in parts if p["hit"] and p["advice"]]
    return {
        "metric": "combo",
        "label": f"组合条件（{'且' if logic == 'and' else '或'}）",
        "value": float(sum(1 for p in parts if p["hit"])),
        "unit": "条命中",
        "threshold": float(len(parts)),
        "op": "==",
        "hit": hit,
        "detail": detail,
        "samples": samples[:6],
        "comparable": any(p["comparable"] for p in parts),
        "advice": advices[0] if advices else "",
        "combo": True,
        "logic": logic,
        "parts": parts,
    }


def cooling_left(rule: Trigger, now: datetime) -> int:
    """返回还需冷却的小时数，0 表示可以触发。"""
    if not rule.last_fired_at:
        return 0
    ready_at = rule.last_fired_at + timedelta(hours=max(1, rule.cooldown_hours))
    if ready_at <= now:
        return 0
    return max(1, int((ready_at - now).total_seconds() // 3600) + 1)


def _fallback(rule: Trigger, result: dict) -> str:
    """LLM 不可用时的规则文案。宁可干巴，也不能没有。"""
    lines = [result["detail"], ""]
    if result["samples"]:
        lines.extend(f"- {s}" for s in result["samples"][:4])
        lines.append("")
    advice = result.get("advice") or ""
    if advice:
        lines.append(f"**建议**：{advice}")
    return "\n".join(lines)


def _compose(db: Session, rule: Trigger, result: dict) -> tuple[str, str, str]:
    """让对应 Agent 用自己的口吻说这句话，失败就退回规则文案。

    返回 (正文, 引擎, run_id)。
    """
    prompt = (
        f"系统监测到一条你负责的预警条件被触发，请用你自己的口吻提醒我。\n\n"
        f"规则名：{rule.name}\n"
        f"当前状态：{result['detail']}\n"
        f"具体样本：\n" + "\n".join(f"- {s}" for s in result["samples"][:5]) + "\n\n"
        f"我给的额外要求：{rule.hint or '无'}\n\n"
        "要求：\n"
        "1. 第一句先说事实（数字和具体对象），别含糊。\n"
        "2. 给 1-2 条今天就能做完的具体动作，不要讲大道理。\n"
        "3. 150 字以内，不要用标题和列表符号。"
    )
    try:
        run = run_agent(db, rule.agent_code, message=prompt, trigger="trigger.fired", use_llm=True)
        if run.output_text and len(run.output_text.strip()) >= 10:
            return run.output_text, run.engine, str(run.id)
    except Exception:  # noqa: BLE001
        pass
    return _fallback(rule, result), "rule", ""


def _fire(db: Session, rule: Trigger, result: dict) -> dict:
    """真触发：生成内容 → 写通知 → 记决策日志 → 更新冷却。"""

    body, engine, run_id = _compose(db, rule, result)
    label = result.get("label") or METRICS.get(rule.metric, {}).get("label", rule.name)
    title = f"[{label}] {result['detail']}"
    if len(title) > 150:
        title = title[:147] + "…"

    item = push(
        db,
        f"trigger_{rule.id}",
        title,
        body,
        rule.agent_code,
        rule.level,
        {
            "trigger_id": rule.id,
            "metric": result.get("metric", rule.metric),
            "value": result["value"],
            "threshold": result.get("threshold", rule.threshold),
            "samples": result["samples"][:5],
            "engine": engine,
            "run_id": run_id,
        },
    )

    # 决策日志：这次插话的依据留档，用户之后可以对这条标「有用 / 没用」
    rationale = [result["detail"]]
    rationale.extend(result["samples"][:3])
    if result.get("combo"):
        joiner = " 且 " if result.get("logic") != "or" else " 或 "
        conds = joiner.join(
            f"{p['label']} {p['op']} {p['threshold']:g}{p['unit']}" for p in result["parts"]
        )
        rationale.append(f"规则：{rule.name}（{conds}）")
    else:
        rationale.append(f"规则：{rule.name}（{rule.metric} {rule.op} {rule.threshold:g}）")
    dec = Decision(
        kind="intervene",
        title=title,
        rationale=rationale,
        inputs={
            "trigger_id": rule.id,
            "metric": result.get("metric", rule.metric),
            "value": result["value"],
            "threshold": result.get("threshold", rule.threshold),
            "combo": bool(result.get("combo")),
            "cooldown_hours": rule.cooldown_hours,
        },
        confidence=0.75 if engine == "llm" else 0.6,
        engine=engine,
        agent_code=rule.agent_code,
        ref_type="notification",
        ref_id=item.id,
        review_at=next_review_at("intervene"),
    )
    db.add(dec)

    rule.last_fired_at = datetime.now()
    rule.fire_count = (rule.fire_count or 0) + 1
    db.commit()

    return {
        "trigger_id": rule.id,
        "name": rule.name,
        "notification_id": item.id,
        "title": title,
        "engine": engine,
        "decision_id": dec.id,
    }


def run_due(db: Session, force: bool = False, limit: int = MAX_FIRE_PER_TICK) -> list[dict]:
    """调度器心跳调用：把过线且不在冷却期的规则跑一遍。

    `force=True` 时忽略冷却期（手动「立即检查」用），但仍然受 limit 约束。
    """
    now = datetime.now()
    rules = list(
        db.scalars(select(Trigger).where(Trigger.enabled.is_(True)).order_by(Trigger.id.asc())).all()
    )
    fired: list[dict] = []
    for rule in rules:
        if len(fired) >= limit:
            break
        if not force and cooling_left(rule, now):
            continue
        result = evaluate(db, rule)
        if not result["hit"]:
            continue
        try:
            fired.append(_fire(db, rule, result))
        except Exception:  # noqa: BLE001
            db.rollback()
            continue
    return fired


BUILTIN_RULES: list[dict] = [
    {
        "name": "连续 3 天没运动",
        "metric": "habit_gap",
        "op": ">=",
        "threshold": 3,
        "target": "运动",
        "agent_code": "guardian",
        "level": "warn",
        "cooldown_hours": 24,
        "hint": "先问一句是不是身体不舒服，别上来就催。",
    },
    {
        "name": "逾期任务堆积",
        "metric": "overdue_tasks",
        "op": ">=",
        "threshold": 3,
        "agent_code": "planner",
        "level": "warn",
        "cooldown_hours": 24,
        "hint": "重点问是不是该砍掉几个，而不是怎么加快。",
    },
    {
        "name": "目标停滞一周",
        "metric": "goal_stalled",
        "op": ">=",
        "threshold": 1,
        "window_days": 7,
        "agent_code": "coach",
        "level": "info",
        "cooldown_hours": 48,
        "hint": "给一个 20 分钟就能完成的最小动作，不要规划整个阶段。",
    },
    {
        "name": "连续几天精力偏低",
        "metric": "energy_low",
        "op": "<=",
        "threshold": 2,
        "window_days": 3,
        "agent_code": "guardian",
        "level": "info",
        "cooldown_hours": 48,
        "hint": "精力是上游，先查睡眠和运动，别谈效率方法。",
    },
    {
        "name": "五天没写日记",
        "metric": "no_journal",
        "op": ">=",
        "threshold": 5,
        "agent_code": "reviewer",
        "level": "info",
        "cooldown_hours": 72,
        "hint": "降低门槛，说三行就够，不要要求写完整篇。",
    },
    {
        # 单条件做不到的事：运动断档本身常见，不值得每次都提醒；
        # 「断档 + 完成率低」同时成立才是真的在滑坡，这时候插话才有分量。
        "name": "运动断档且任务拖沓",
        "metric": "habit_gap",
        "op": ">=",
        "threshold": 3,
        "target": "运动",
        "conditions": [
            {"metric": "habit_gap", "op": ">=", "threshold": 3, "window_days": 7, "target": "运动"},
            {"metric": "done_rate", "op": "<=", "threshold": 50, "window_days": 7, "target": ""},
        ],
        "logic": "and",
        "agent_code": "coach",
        "level": "warn",
        "cooldown_hours": 48,
        "hint": "两件事同时塌了，别再分别建议。问一句最近是不是有事占住了时间，然后只给一个动作。",
    },
]


def ensure_builtin(db: Session) -> int:
    """补齐内置规则。按名字判重，老库也能升级，不会覆盖用户改过的规则。"""
    existing = {name for name in db.scalars(select(Trigger.name)).all()}
    added = 0
    for spec in BUILTIN_RULES:
        if spec["name"] in existing:
            continue
        conditions = spec.get("conditions")
        db.add(
            Trigger(
                name=spec["name"],
                metric=spec["metric"],
                op=spec["op"],
                threshold=float(spec["threshold"]),
                window_days=int(spec.get("window_days", 7)),
                target=spec.get("target", ""),
                conditions=[dict(c) for c in conditions] if conditions else None,
                logic=spec.get("logic", "and"),
                agent_code=spec["agent_code"],
                level=spec.get("level", "warn"),
                cooldown_hours=int(spec.get("cooldown_hours", 24)),
                hint=spec.get("hint", ""),
                enabled=True,
                builtin=True,
            )
        )
        added += 1
    if added:
        db.commit()
    return added


def summary(db: Session) -> dict:
    """规则总览：几条启用、今天触发了几次、有没有正在冷却的。"""
    now = datetime.now()
    rules = list(db.scalars(select(Trigger).order_by(Trigger.id.asc())).all())
    cooling = []
    for r in rules:
        left = cooling_left(r, now)
        if left:
            cooling.append({"id": r.id, "name": r.name, "hours_left": left})
    return {
        "total": len(rules),
        "enabled": sum(1 for r in rules if r.enabled),
        "fired_total": sum(r.fire_count or 0 for r in rules),
        "cooling": cooling,
    }
