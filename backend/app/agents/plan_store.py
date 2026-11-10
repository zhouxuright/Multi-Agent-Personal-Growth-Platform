"""计划的生命周期管理：待确认查询 + 过期作废。

为什么需要过期：
待确认计划会锁住整个会话的写操作（防止模型绕过用户确认自己动手）。
但用户可能看完就把页面关了，这张卡会一直压在会话里 ——
闸门永远锁着，下次在这个会话里问别的事也改不动数据，
`propose_plan` 还会因为「已有同内容待确认」把新计划也吞掉。
所以超过 TTL 自动作废，闸门随之解除。
"""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Plan

PENDING_TTL_HOURS = 24


def expire_stale(db: Session, hours: int = PENDING_TTL_HOURS) -> int:
    """把超时未确认的计划标成 expired，返回作废条数。"""
    cutoff = datetime.now() - timedelta(hours=hours)
    rows = db.scalars(
        select(Plan).where(Plan.status == "pending", Plan.created_at < cutoff)
    ).all()
    for plan in rows:
        plan.status = "expired"
    if rows:
        db.commit()
    return len(rows)


def pending_for(db: Session, conversation_id: int | None) -> Plan | None:
    """取会话里最新的待确认计划（没有则 None）。"""
    if not conversation_id:
        return None
    return db.scalar(
        select(Plan)
        .where(Plan.conversation_id == conversation_id, Plan.status == "pending")
        .order_by(Plan.id.desc())
    )


def to_out(plan: Plan):
    """ORM → 出参，顺手补上 Agent 花名。多个路由都要用，放这里避免互相 import。"""
    from ..schemas import PlanOut
    from .registry import AGENT_MAP

    out = PlanOut.model_validate(plan)
    out.agent_name = AGENT_MAP.get(plan.agent_code, {}).get("name", plan.agent_code)
    return out
