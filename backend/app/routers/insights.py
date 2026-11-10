"""洞察 / 周报接口：复盘官的产出物。"""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..agents.orchestrator import emit_event, run_agent
from ..agents.stats import compute_streak, today_stats
from ..database import get_db
from ..models import Conversation, Insight, Message
from ..schemas import Envelope, InsightOut
from .common import ok

router = APIRouter(prefix="/insights", tags=["insights"])


@router.get("", response_model=Envelope[list[InsightOut]])
def list_insights(
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    items = db.scalars(
        select(Insight).order_by(Insight.created_at.desc()).limit(limit)
    ).all()
    return ok([InsightOut.model_validate(i) for i in items])


@router.post("/generate", response_model=Envelope[InsightOut])
def generate_insight(period: str = Query(default="weekly"), db: Session = Depends(get_db)):
    run = run_agent(db, "reviewer", message="请基于当前数据生成本周复盘", trigger="manual")

    stats = today_stats(db)
    streak = compute_streak(db)
    score = int(
        min(
            100,
            stats["focus_score"] * 0.5
            + min(streak, 20) * 1.5
            + (20 if stats["journal_written"] else 0),
        )
    )

    title = {
        "weekly": "本周复盘报告",
        "monthly": "本月复盘报告",
        "daily": "今日复盘",
    }.get(period, "复盘报告")

    insight = Insight(
        agent_code="reviewer",
        title=f"{title} · 连续 {streak} 天",
        content=run.output_text,
        period=period,
        score=score,
    )
    db.add(insight)
    db.commit()
    db.refresh(insight)

    # 为这份周报建一条会话：周报本身作为首条 assistant 消息，追问时上下文完整
    conv = Conversation(
        agent_code="reviewer",
        title=f"{title} · 对话",
        message_count=1,
    )
    db.add(conv)
    db.commit()
    db.refresh(conv)
    db.add(
        Message(
            conversation_id=conv.id,
            role="assistant",
            content=run.output_text,
            engine=run.engine,
            latency_ms=run.latency_ms,
        )
    )
    db.commit()

    emit_event(
        db,
        "insight.generated",
        f"复盘官生成{title}（健康分 {score}）",
        source="reviewer",
        payload={"insight_id": insight.id, "score": score, "conversation_id": conv.id},
    )
    out = InsightOut.model_validate(insight)
    out.conversation_id = conv.id
    return ok(out, "复盘已生成")


@router.get("/{insight_id}", response_model=Envelope[InsightOut])
def get_insight(insight_id: int, db: Session = Depends(get_db)):
    insight = db.get(Insight, insight_id)
    if not insight:
        raise HTTPException(status_code=404, detail="洞察不存在")
    return ok(InsightOut.model_validate(insight))


@router.delete("/{insight_id}", response_model=Envelope[dict])
def delete_insight(insight_id: int, db: Session = Depends(get_db)):
    insight = db.get(Insight, insight_id)
    if not insight:
        raise HTTPException(status_code=404, detail="洞察不存在")
    db.delete(insight)
    db.commit()
    return ok({"deleted": insight_id}, "已删除")
