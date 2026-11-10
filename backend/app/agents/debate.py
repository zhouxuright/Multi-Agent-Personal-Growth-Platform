"""Agent 圆桌：规划师提案 → 复盘官质疑 → 规划师回应 → 复盘官总结。"""
from __future__ import annotations

from sqlalchemy.orm import Session

from ..models import Debate
from .context import build_context
from .conversation import _snapshot
from .engine import RULE_ENGINE
from .llm import available, chat_completion
from .registry import AGENT_MAP

DEFAULT_TOPIC = "今天的任务优先级排序是否合理？"

STEPS: list[tuple[str, str]] = [
    ("planner", "给出你今天的优先级排序方案，并说明排序依据。控制在 150 字内，用要点列表。"),
    ("reviewer", "基于真实数据，指出上面方案至少一个不合理之处，说明你的判断依据。控制在 150 字内。"),
    ("planner", "回应复盘官的质疑：明确接受哪些、反驳哪些，并给出调整后的方案。控制在 120 字内。"),
    ("reviewer", "用一句话给出本次讨论的结论，并给出一个用户今天就能执行的动作。控制在 100 字内。"),
]


def _transcript_text(transcript: list[dict]) -> str:
    if not transcript:
        return "（还没有人发言）"
    return "\n\n".join(
        f"【{t['name']}·{t['role']}】\n{t['content']}" for t in transcript
    )


def _fallback(code: str, ctx: dict, transcript: list[dict], instruction: str) -> str:
    if code == "reviewer" and transcript:
        lowest = min(ctx["radar"], key=lambda r: r["score"])
        return (
            f"**我的质疑**：这个排序把任务完成率当成唯一目标，但你的「{lowest['label']}」"
            f"维度只有 {lowest['score']} 分，是五维里最低的。今天至少应该留 25 分钟给它，"
            "否则短期产出会持续透支长期底盘。"
        )
    if code == "planner" and transcript:
        return (
            "**接受一部分**：同意给短板维度留时间。**反驳一点**：今天有硬截止任务，"
            "优先级不能只按分数排。调整方案：先做 P1 的核心切片 50 分钟，再插入 25 分钟短板动作，其余顺延。"
        )
    rule = RULE_ENGINE.get(code)
    return (rule(ctx) if rule else "暂无发言")[:420]


def _speak(
    code: str,
    ctx: dict,
    topic: str,
    transcript: list[dict],
    instruction: str,
) -> tuple[str, str]:
    agent = AGENT_MAP[code]
    system = (
        f"{agent['system_prompt']}\n\n"
        f"【用户实时数据】\n{_snapshot(ctx)}\n\n"
        f"【本次议题】{topic}\n\n"
        f"【已有发言】\n{_transcript_text(transcript)}\n\n"
        f"【本轮任务】{instruction}\n\n"
        "要求：直接输出发言正文。不要复述别人，不要写「作为XX」这类开场。"
        "用 Markdown，控制在要求字数内，必须引用具体数据。"
    )
    if available():
        text = chat_completion(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": instruction},
            ],
            temperature=0.75,
            max_tokens=420,
        )
        if text:
            return text, "llm"
    return _fallback(code, ctx, transcript, instruction), "rule"


def run_debate(db: Session, topic: str | None = None) -> Debate:
    topic_text = (topic or DEFAULT_TOPIC).strip()[:150] or DEFAULT_TOPIC
    ctx = build_context(db)
    transcript: list[dict] = []

    for idx, (code, instruction) in enumerate(STEPS, start=1):
        content, engine = _speak(code, ctx, topic_text, transcript, instruction)
        agent = AGENT_MAP[code]
        transcript.append(
            {
                "round": idx,
                "agent_code": code,
                "name": agent["name"],
                "role": agent["role"],
                "emoji": agent["emoji"],
                "color": agent["color"],
                "content": content,
                "engine": engine,
            }
        )

    debate = Debate(
        topic=topic_text,
        participants=["planner", "reviewer"],
        transcript=transcript,
        conclusion=transcript[-1]["content"] if transcript else "",
        rounds=len(transcript),
    )
    db.add(debate)
    db.commit()
    db.refresh(debate)
    return debate
