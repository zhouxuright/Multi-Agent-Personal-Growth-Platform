"""多 Agent 分工求解（D）。

一个问题同时抛给 2-3 位 Agent：各自带着自己的真实数据、只从自己的职责视角给判断，
最后交给主责 Agent 做汇总，输出「共识 / 分歧 / 先做哪一件」。

和圆桌互评的区别：
- 圆桌互评（debates）：对**同一个产出**打分挑刺
- 分工求解（team）：对**同一个问题**给出互补的解法，再合成一份可执行方案
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Agent, AgentRun
from . import decision as dec
from . import llm
from . import memory as mem
from .context import build_context
from .conversation import build_system_prompt, rule_reply
from .intent import route_intent
from .llm import available, chat_message
from .registry import AGENT_MAP

MAX_MEMBERS = 3

# 每个 Agent 在会诊里负责的那一块
ANGLE = {
    "planner": "时间与优先级",
    "coach": "学习与认知",
    "guardian": "身体与习惯",
    "banker": "钱与消费",
    "reviewer": "复盘与情绪",
}

# 问题里出现这些词，就再叫上对应领域的 Agent 一起看
DOMAIN_HINTS = {
    "banker": ("钱", "存", "预算", "消费", "花销", "工资", "理财", "账单", "省钱", "开销"),
    "guardian": ("睡", "运动", "健康", "跑步", "精力", "身体", "习惯", "熬夜", "膝盖", "累"),
    "coach": ("学", "背", "复习", "考试", "读书", "课程", "笔记", "理解", "掌握", "技能"),
    "planner": ("时间", "安排", "排", "拖延", "效率", "截止", "计划", "优先级", "忙", "来不及"),
    "reviewer": ("复盘", "总结", "情绪", "状态", "反思", "这周", "这个月", "最近"),
}

# 关键词没命中时，按这个顺序补人，保证视角互补
FALLBACK_ORDER = ("guardian", "planner", "banker", "coach", "reviewer")

MEMBER_RULE = (
    "\n\n【团队会诊规则】你现在是团队会诊的一员，只从「{angle}」这个视角回答。\n"
    "- 直接给判断，不要复述问题，不要客套\n"
    "- 2-3 条最关键的建议，总共 150 字以内\n"
    "- 明确说出你认为最该先做的一件事\n"
    "- 不要替别的领域下结论，也不要面面俱到\n"
)

SYNTH_RULE = (
    "\n\n【汇总规则】你刚主持完一次团队会诊，下面是各成员的观点。"
    "请合成一份用户能直接照做的方案，用 Markdown：\n"
    "### 一句话结论\n"
    "### 分工建议（谁负责什么，2-4 条，标注是谁的观点）\n"
    "### 今天就能开始的一件事\n"
    "### 需要放弃或推迟什么\n"
    "要有取舍，不要罗列所有人原话，250 字以内。"
)


def _angle(code: str) -> str:
    return ANGLE.get(code, AGENT_MAP.get(code, {}).get("domain", "综合"))


def pick_members(question: str, size: int = MAX_MEMBERS) -> tuple[str, list[str], str]:
    """返回 (主责 Agent, 参与的成员列表, 选人理由)。"""
    primary, reason, _method, _conf = route_intent(question)
    members = [primary]

    hits: list[tuple[int, str]] = []
    for code, words in DOMAIN_HINTS.items():
        if code == primary:
            continue
        n = sum(1 for w in words if w in question)
        if n:
            hits.append((n, code))
    hits.sort(reverse=True)
    for _n, code in hits:
        if len(members) >= size:
            break
        members.append(code)

    for code in FALLBACK_ORDER:
        if len(members) >= size:
            break
        if code not in members:
            members.append(code)

    return primary, members[:size], reason


def _member_payload(db: Session, code: str, question: str, ctx: dict) -> list[dict]:
    agent = db.scalar(select(Agent).where(Agent.code == code))
    if agent is None:
        return []
    memories = mem.pick(db, code)
    system = build_system_prompt(agent, ctx, list(memories))
    system += MEMBER_RULE.format(angle=_angle(code))
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": question},
    ]


def _ask(payload: list[dict]) -> tuple[str | None, int]:
    started = time.perf_counter()
    msg = chat_message(payload, temperature=0.6, max_tokens=420)
    ms = int((time.perf_counter() - started) * 1000)
    if msg is None:
        return None, ms
    return (msg.get("content") or "").strip() or None, ms


def solve(db: Session, question: str, agents: list[str] | None = None) -> dict:
    """跑一次团队会诊，返回成员观点 + 汇总方案。"""
    question = (question or "").strip()
    if not question:
        raise ValueError("问题不能为空")

    primary, picked, reason = pick_members(question)
    if agents:
        # 用户手选的成员优先，但主责 Agent 必须在场
        manual = [c for c in agents if c in AGENT_MAP]
        picked = list(dict.fromkeys([primary, *manual]))[:MAX_MEMBERS]
    if primary not in picked:
        picked.insert(0, primary)

    ctx = build_context(db, question)
    payloads = {code: _member_payload(db, code, question, ctx) for code in picked}

    members: list[dict] = []
    if available():
        # 只把网络调用丢进线程池，Session 全程留在主线程
        with ThreadPoolExecutor(max_workers=len(picked)) as pool:
            futures = {code: pool.submit(_ask, payloads[code]) for code in picked if payloads[code]}
            for code in picked:
                fut = futures.get(code)
                text, ms = fut.result() if fut else (None, 0)
                if not text:
                    text, engine = rule_reply(code, ctx, question, []), "rule"
                else:
                    engine = "llm"
                members.append(_member(code, text, ms, engine))
    else:
        for code in picked:
            members.append(_member(code, rule_reply(code, ctx, question, []), 0, "rule"))

    synthesis, synth_ms = _synthesize(db, primary, question, members, ctx)
    # 成员是并行的，总耗时不能把三个人的耗时相加 —— 那会把 3 秒说成 9 秒。
    # 真实墙钟 ≈ 最慢的那位 + 汇总。
    total = max((m["latency_ms"] for m in members), default=0) + synth_ms

    record = AgentRun(
        agent_code=primary,
        trigger_event="team.solve",
        input_summary=question[:250],
        output_text=synthesis[:2000],
        actions={},
        status="success",
        engine="team",
        latency_ms=total,
    )
    llm.apply_usage(record)
    db.add(record)
    db.flush()
    record.actions = {
        "question": question,
        "reason": reason,
        "members": [
            {"code": m["code"], "name": m["name"], "angle": m["angle"], "reply": m["reply"]}
            for m in members
        ],
        "synthesis": synthesis,
    }
    db.commit()
    db.refresh(record)

    # 会诊决策留档：为什么派这几个人、谁主责、各自动用了什么引擎
    llm_count = sum(1 for m in members if m["engine"] == "llm")
    rationale = [
        f"主责是 {AGENT_MAP.get(primary, {}).get('name', primary)}：{reason}",
        f"参战 {len(members)} 人：" + "、".join(m["name"] for m in members),
        f"{llm_count} 人走了模型、{len(members) - llm_count} 人走了规则引擎",
    ]
    dec.log(
        db,
        "consult",
        f"团队会诊：{question[:60]}",
        rationale,
        {
            "question": question[:200],
            "primary": primary,
            "members": [m["code"] for m in members],
            "latency_ms": total,
        },
        0.8 if llm_count == len(members) else 0.6,
        "llm" if llm_count else "rule",
        primary,
        "agent_run",
        record.id,
    )

    return {
        "question": question,
        "primary": primary,
        "reason": reason,
        "members": members,
        "synthesis": synthesis,
        "run_id": record.id,
    }


def _member(code: str, reply: str, ms: int, engine: str) -> dict:
    spec = AGENT_MAP.get(code, {})
    return {
        "code": code,
        "name": spec.get("name", code),
        "role": spec.get("role", ""),
        "emoji": spec.get("emoji", "🤖"),
        "color": spec.get("color", "#7c5cff"),
        "angle": _angle(code),
        "reply": reply,
        "latency_ms": ms,
        "engine": engine,
    }


def _synthesize(
    db: Session, primary: str, question: str, members: list[dict], ctx: dict
) -> tuple[str, int]:
    """主责 Agent 汇总。LLM 不可用时退化成模板拼接，保证接口永远有结果。"""
    if available():
        agent = db.scalar(select(Agent).where(Agent.code == primary))
        if agent is not None:
            memories = mem.pick(db, primary)
            system = build_system_prompt(agent, ctx, list(memories)) + SYNTH_RULE
            lines = [f"【会诊问题】{question}", "", "【各成员观点】"]
            for m in members:
                lines.append(f"### {m['name']}（{m['angle']}）")
                lines.append(m["reply"])
                lines.append("")
            payload = [
                {"role": "system", "content": system},
                {"role": "user", "content": "\n".join(lines)},
            ]
            text, ms = _ask(payload)
            if text:
                return text, ms

    name = AGENT_MAP.get(primary, {}).get("name", primary)
    lines = [
        "### 一句话结论",
        f"{name} 牵头，{len(members)} 位 Agent 各看了一块，先把最短板补上再谈优化。",
        "",
        "### 分工建议",
    ]
    for m in members:
        first = next((ln.strip() for ln in m["reply"].splitlines() if ln.strip()), "")
        lines.append(f"- **{m['name']}**（{m['angle']}）：{first[:60]}")
    lines += [
        "",
        "### 今天就能开始的一件事",
        "挑上面任意一条最小动作，5 分钟内做完第一步。",
        "",
        "### 需要放弃或推迟什么",
        "今天不要再加新目标，先把已有的做完。",
    ]
    return "\n".join(lines), 0
