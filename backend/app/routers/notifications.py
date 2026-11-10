"""通知中心接口：Agent 主动推送的站内消息。"""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..agents.proactive import (
    ensure_daily_brief,
    ensure_habit_alert,
    ensure_weekly_review,
)
from ..database import get_db
from ..models import Notification
from ..schemas import Envelope, NotificationOut, UnreadCount
from .common import ok

router = APIRouter(prefix="/notifications", tags=["notifications"])

TRIGGERS = {
    "daily_brief": ensure_daily_brief,
    "habit_alert": ensure_habit_alert,
    "weekly_review": ensure_weekly_review,
}


@router.get("", response_model=Envelope[list[NotificationOut]])
def list_notifications(
    limit: int = Query(default=30, ge=1, le=100),
    unread_only: bool = Query(default=False),
    db: Session = Depends(get_db),
):
    stmt = select(Notification).order_by(Notification.created_at.desc(), Notification.id.desc()).limit(limit)
    if unread_only:
        stmt = stmt.where(Notification.read.is_(False))
    items = db.scalars(stmt).all()
    return ok([NotificationOut.model_validate(n) for n in items])


@router.get("/unread-count", response_model=Envelope[UnreadCount])
def unread_count(db: Session = Depends(get_db)):
    unread = db.scalar(
        select(func.count(Notification.id)).where(Notification.read.is_(False))
    ) or 0
    total = db.scalar(select(func.count(Notification.id))) or 0
    return ok(UnreadCount(unread=unread, total=total))


@router.post("/{notification_id}/read", response_model=Envelope[NotificationOut])
def mark_read(notification_id: int, db: Session = Depends(get_db)):
    item = db.get(Notification, notification_id)
    if not item:
        raise HTTPException(status_code=404, detail="通知不存在")
    item.read = True
    db.commit()
    db.refresh(item)
    return ok(NotificationOut.model_validate(item), "已读")


@router.post("/read-all", response_model=Envelope[dict])
def mark_all_read(db: Session = Depends(get_db)):
    items = db.scalars(select(Notification).where(Notification.read.is_(False))).all()
    for item in items:
        item.read = True
    db.commit()
    return ok({"updated": len(items)}, f"已标记 {len(items)} 条为已读")


@router.delete("/{notification_id}", response_model=Envelope[dict])
def delete_notification(notification_id: int, db: Session = Depends(get_db)):
    item = db.get(Notification, notification_id)
    if not item:
        raise HTTPException(status_code=404, detail="通知不存在")
    db.delete(item)
    db.commit()
    return ok({"deleted": notification_id}, "已删除")


@router.post("/trigger", response_model=Envelope[NotificationOut | None])
def trigger(
    kind: str = Query(default="daily_brief"),
    force: bool = Query(default=True),
    db: Session = Depends(get_db),
):
    """手动触发一次主动推送，方便演示与测试。"""
    fn = TRIGGERS.get(kind)
    if fn is None:
        raise HTTPException(status_code=404, detail=f"未知的推送类型: {kind}")
    item = fn(db, force=force)
    if item is None:
        return ok(None, "本次没有需要推送的内容")
    return ok(NotificationOut.model_validate(item), "已推送")
