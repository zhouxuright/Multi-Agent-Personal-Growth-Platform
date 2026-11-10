"""总览看板：一次请求返回首页所有数据，减少前端瀑布请求。"""
from datetime import date

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..agents.registry import QUOTES
from ..agents.stats import compute_streak, get_user, level_info, radar_scores, today_stats, weekly_series
from ..config import settings
from ..database import get_db
from ..models import Agent, Event, Task
from ..schemas import DashboardOverview, Envelope, EventOut, TaskOut, UserOut
from .common import agent_outs, ok

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


@router.get("/overview", response_model=Envelope[DashboardOverview])
def overview(db: Session = Depends(get_db)):
    user = get_user(db)
    agents = db.scalars(select(Agent).order_by(Agent.id)).all()
    events = db.scalars(select(Event).order_by(Event.created_at.desc()).limit(12)).all()
    tasks = db.scalars(
        select(Task).where(Task.status != "done").order_by(Task.priority, Task.due_date)
    ).all()

    data = DashboardOverview(
        user=UserOut.model_validate(user),
        level=level_info(user.xp),
        streak=compute_streak(db),
        today=today_stats(db),
        radar=radar_scores(db),
        weekly=weekly_series(db),
        agents=agent_outs(db, list(agents)),
        recent_events=[EventOut.model_validate(e) for e in events],
        top_tasks=[TaskOut.model_validate(t) for t in tasks[:5]],
        quote=QUOTES[date.today().toordinal() % len(QUOTES)],
        llm_enabled=settings.llm_enabled,
    )
    return ok(data)
