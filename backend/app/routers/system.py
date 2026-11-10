"""健康检查与系统元信息。"""
from datetime import datetime

from fastapi import APIRouter
from sqlalchemy import text

from ..config import settings
from ..database import engine
from ..schemas import Envelope
from .common import ok

router = APIRouter(tags=["system"])


@router.get("/health", response_model=Envelope[dict])
def health():
    db_ok = True
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception:
        db_ok = False
    return ok(
        {
            "status": "healthy" if db_ok else "degraded",
            "app": settings.APP_NAME,
            "version": settings.APP_VERSION,
            "database": "connected" if db_ok else "unreachable",
            "llm": "enabled" if settings.llm_enabled else "rule-engine",
            "time": datetime.now().isoformat(timespec="seconds"),
        }
    )


@router.get("/meta", response_model=Envelope[dict])
def meta():
    return ok(
        {
            "domains": [
                {"key": "knowledge", "label": "知识", "color": "#22d3ee"},
                {"key": "health", "label": "健康", "color": "#34d399"},
                {"key": "efficiency", "label": "效率", "color": "#7c5cff"},
                {"key": "finance", "label": "财务", "color": "#fbbf24"},
                {"key": "mind", "label": "心智", "color": "#f472b6"},
            ],
            "priorities": [
                {"value": 1, "label": "P1 紧急重要"},
                {"value": 2, "label": "P2 重要"},
                {"value": 3, "label": "P3 常规"},
                {"value": 4, "label": "P4 有空再做"},
            ],
            "statuses": ["todo", "doing", "done"],
            "event_types": [
                "task.completed",
                "task.overdue",
                "habit.checkin",
                "habit.missed",
                "journal.created",
                "goal.created",
                "agent.run",
            ],
        }
    )
