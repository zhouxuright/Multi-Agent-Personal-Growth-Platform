"""Agent 圆桌接口。"""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..agents.debate import run_debate
from ..agents.orchestrator import emit_event
from ..database import get_db
from ..models import Debate
from ..schemas import DebateCreate, DebateOut, Envelope
from .common import ok

router = APIRouter(prefix="/debates", tags=["debates"])


@router.get("", response_model=Envelope[list[DebateOut]])
def list_debates(
    limit: int = Query(default=10, ge=1, le=50),
    db: Session = Depends(get_db),
):
    items = db.scalars(
        select(Debate).order_by(Debate.created_at.desc(), Debate.id.desc()).limit(limit)
    ).all()
    return ok([DebateOut.model_validate(d) for d in items])


@router.post("", response_model=Envelope[DebateOut])
def create_debate(body: DebateCreate, db: Session = Depends(get_db)):
    debate = run_debate(db, body.topic)
    emit_event(
        db,
        "debate.finished",
        f"圆桌讨论完成：{debate.topic}",
        source="planner",
        payload={"debate_id": debate.id, "rounds": debate.rounds},
    )
    return ok(DebateOut.model_validate(debate), "讨论完成")


@router.get("/{debate_id}", response_model=Envelope[DebateOut])
def get_debate(debate_id: int, db: Session = Depends(get_db)):
    debate = db.get(Debate, debate_id)
    if not debate:
        raise HTTPException(status_code=404, detail="讨论不存在")
    return ok(DebateOut.model_validate(debate))


@router.delete("/{debate_id}", response_model=Envelope[dict])
def delete_debate(debate_id: int, db: Session = Depends(get_db)):
    debate = db.get(Debate, debate_id)
    if not debate:
        raise HTTPException(status_code=404, detail="讨论不存在")
    db.delete(debate)
    db.commit()
    return ok({"deleted": debate_id}, "已删除")
