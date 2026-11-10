"""领域事件流接口：Agent 协作的审计日志。"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Event
from ..schemas import Envelope, EventOut
from .common import ok

router = APIRouter(prefix="/events", tags=["events"])


@router.get("", response_model=Envelope[list[EventOut]])
def list_events(
    limit: int = Query(default=30, ge=1, le=200),
    type: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    stmt = select(Event).order_by(Event.created_at.desc(), Event.id.desc()).limit(limit)
    if type:
        stmt = stmt.where(Event.type == type)
    events = db.scalars(stmt).all()
    return ok([EventOut.model_validate(e) for e in events])
