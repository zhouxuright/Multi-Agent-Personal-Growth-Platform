"""主动干预：Agent 不等你开口，按时间点主动推送。"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Habit, HabitLog, Notification
from .orchestrator import run_agent

DAILY_BRIEF_HOUR = 8
HABIT_ALERT_HOUR = 20
WEEKLY_WEEKDAY = 0
WEEKLY_HOUR = 9


def _today_has(db: Session, ntype: str) -> bool:
    today = date.today()
    count = db.scalar(
        select(func.count(Notification.id)).where(
            Notification.type == ntype,
            func.date(Notification.created_at) == today,
        )
    )
    return bool(count)


def push(
    db: Session,
    ntype: str,
    title: str,
    content: str,
    agent_code: str,
    level: str = "info",
    payload: dict | None = None,
) -> Notification:
    """当天同类型通知只保留一条：已存在则原地刷新，避免重复推送刷屏。

    条件触发（trigger.py）也走这里，所以冷却期算漏了也不会连刷几条。
    """
    today = date.today()
    existing = db.scalar(
        select(Notification)
        .where(
            Notification.type == ntype,
            func.date(Notification.created_at) == today,
        )
        .order_by(Notification.id.desc())
        .limit(1)
    )
    if existing is not None:
        existing.title = title
        existing.content = content
        existing.agent_code = agent_code
        existing.level = level
        existing.payload = payload or {}
        existing.read = False
        existing.created_at = datetime.now()
        db.commit()
        db.refresh(existing)
        return existing

    item = Notification(
        type=ntype,
        title=title,
        content=content,
        agent_code=agent_code,
        level=level,
        payload=payload or {},
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


def ensure_daily_brief(db: Session, force: bool = False) -> Notification | None:
    """每天 8 点后推一份今日作战地图。"""
    now = datetime.now()
    if not force:
        if now.hour < DAILY_BRIEF_HOUR:
            return None
        if _today_has(db, "daily_brief"):
            return None

    run = run_agent(db, "planner", trigger="day.start", use_llm=True)
    return push(
        db,
        "daily_brief",
        f"今日作战地图 · {now.month}月{now.day}日",
        run.output_text,
        "planner",
        "info",
        {"run_id": run.id, "engine": run.engine},
    )


def ensure_habit_alert(db: Session, force: bool = False) -> Notification | None:
    """每天 20 点检查：有 streak 但今天没打卡的习惯，交给守夜干预。"""
    now = datetime.now()
    if not force:
        if now.hour < HABIT_ALERT_HOUR:
            return None
        if _today_has(db, "habit_alert"):
            return None

    today = date.today()
    habits = db.scalars(select(Habit)).all()
    checked = {
        log.habit_id
        for log in db.scalars(select(HabitLog).where(HabitLog.checkin_date == today))
    }
    risky = [h for h in habits if h.id not in checked and h.streak > 0]
    if not risky:
        return None

    names = "、".join(h.name for h in risky[:3])
    run = run_agent(db, "guardian", trigger="habit.missed", use_llm=True)
    return push(
        db,
        "habit_alert",
        f"{len(risky)} 个习惯今天还没打卡",
        run.output_text,
        "guardian",
        "warn",
        {"habits": [h.name for h in risky], "preview": names},
    )


def ensure_weekly_review(db: Session, force: bool = False) -> Notification | None:
    """每周一 9 点后推一份周报。"""
    now = datetime.now()
    if not force:
        if now.weekday() != WEEKLY_WEEKDAY or now.hour < WEEKLY_HOUR:
            return None
        if _today_has(db, "weekly_review"):
            return None

    run = run_agent(db, "reviewer", message="请生成本周复盘", trigger="weekly.review", use_llm=True)
    return push(
        db,
        "weekly_review",
        "本周复盘已生成",
        run.output_text,
        "reviewer",
        "info",
        {"run_id": run.id},
    )


def tick(db: Session) -> list[str]:
    """调度器每次心跳调用，返回本次新生成的通知类型。"""
    created: list[str] = []
    for fn in (ensure_daily_brief, ensure_habit_alert, ensure_weekly_review):
        try:
            item = fn(db)
            if item:
                created.append(item.type)
        except Exception:
            continue
    return created
