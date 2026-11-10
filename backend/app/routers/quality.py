"""反馈与采纳率：让「这个 Agent 到底靠不靠谱」变成可测量的数字。

三个动作：
1. 给某条回复打分（有用 / 没用 / 取消）——一条消息只保留一个最新评价。
2. 差评时把「用户为什么觉得没用」写进该 Agent 的私有记忆，
   下一轮对话自动带上，形成纠错闭环。
3. 按 Agent 汇总采纳率，用于横向对比谁的输出真被用上了。
"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..agents import memory as mem
from ..agents.orchestrator import emit_event
from ..agents.registry import AGENT_MAP
from ..database import get_db
from ..models import Conversation, Message
from ..schemas import Envelope, FeedbackRequest, FeedbackResult, MessageOut, QualityOut
from .common import ok

router = APIRouter(tags=["quality"])


def _quality_map(db: Session) -> dict[str, QualityOut]:
    """一次查询把所有 Agent 的回复数与评价分布捞出来。"""
    rows = db.execute(
        select(Conversation.agent_code, Message.feedback, func.count(Message.id))
        .join(Message, Message.conversation_id == Conversation.id)
        .where(Message.role == "assistant")
        .group_by(Conversation.agent_code, Message.feedback)
    ).all()

    buckets: dict[str, dict[str, int]] = {}
    for code, feedback, count in rows:
        slot = buckets.setdefault(code, {"total": 0, "positive": 0, "negative": 0})
        slot["total"] += int(count)
        if feedback == 1:
            slot["positive"] += int(count)
        elif feedback == -1:
            slot["negative"] += int(count)

    out: dict[str, QualityOut] = {}
    for code in AGENT_MAP:
        slot = buckets.get(code, {"total": 0, "positive": 0, "negative": 0})
        rated = slot["positive"] + slot["negative"]
        out[code] = QualityOut(
            agent_code=code,
            rated=rated,
            positive=slot["positive"],
            negative=slot["negative"],
            adoption_rate=round(slot["positive"] / rated, 3) if rated else 0.0,
            total_replies=slot["total"],
        )
    return out


@router.get("/quality", response_model=Envelope[list[QualityOut]])
def all_quality(db: Session = Depends(get_db)):
    """全部 Agent 的采纳率，按采纳率与评价数排序。"""
    items = list(_quality_map(db).values())
    items.sort(key=lambda q: (q.adoption_rate, q.rated), reverse=True)
    return ok(items)


@router.get("/agents/{code}/quality", response_model=Envelope[QualityOut])
def agent_quality(code: str, db: Session = Depends(get_db)):
    if code not in AGENT_MAP:
        raise HTTPException(status_code=404, detail=f"Agent 不存在: {code}")
    return ok(_quality_map(db)[code])


@router.post("/messages/{message_id}/feedback", response_model=Envelope[FeedbackResult])
def submit_feedback(message_id: int, body: FeedbackRequest, db: Session = Depends(get_db)):
    """value: 1 有用 / -1 没用 / 0 取消评价。"""
    if body.value not in (1, -1, 0):
        raise HTTPException(status_code=422, detail="value 只能是 1、-1 或 0")

    message = db.get(Message, message_id)
    if message is None:
        raise HTTPException(status_code=404, detail="消息不存在")
    if message.role != "assistant":
        raise HTTPException(status_code=422, detail="只能评价 Agent 的回复")

    conv = db.get(Conversation, message.conversation_id)
    agent_code = conv.agent_code if conv else ""

    message.feedback = None if body.value == 0 else body.value
    message.feedback_note = (body.note or "").strip()[:200]
    db.commit()
    db.refresh(message)

    memory_id: int | None = None
    if body.value == -1 and message.feedback_note and agent_code:
        # 差评反写记忆：下次同类问题先避开这个坑
        item = mem.remember(
            db,
            agent_code,
            f"用户否定了这条建议（{message.feedback_note}），以后避免类似回答",
            scope=mem.AGENT,
            importance=0.85,
            kind="correction",
        )
        memory_id = item.id

    if agent_code:
        emit_event(
            db,
            "message.feedback",
            f"{AGENT_MAP.get(agent_code, {}).get('name', agent_code)} 收到"
            + ("好评" if body.value == 1 else "差评" if body.value == -1 else "评价撤销"),
            source=agent_code,
            payload={
                "message_id": message.id,
                "value": body.value,
                "note": message.feedback_note,
            },
        )

    quality = _quality_map(db).get(agent_code)
    return ok(
        FeedbackResult(
            message=MessageOut.model_validate(message),
            quality=quality,
            memory_id=memory_id,
        ),
        "感谢反馈" if body.value else "已取消评价",
    )
