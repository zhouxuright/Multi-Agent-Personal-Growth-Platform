"""上下文构建：把数据库里的真实状态压缩成 Agent 可用的结构化快照。"""
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Goal, Habit, HabitLog, Journal, Task
from .stats import compute_streak, get_user, level_info, radar_scores, today_stats, weekly_series

WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def build_context(db: Session, message: str = "") -> dict:
    today = date.today()
    week_ago = today - timedelta(days=6)

    user = get_user(db)

    tasks = db.scalars(select(Task)).all()
    goals = db.scalars(select(Goal).where(Goal.status == "active")).all()
    habits = db.scalars(select(Habit)).all()
    logs = db.scalars(select(HabitLog)).all()
    journals = db.scalars(
        select(Journal).order_by(Journal.created_at.desc()).limit(10)
    ).all()

    goal_map = {g.id: g.title for g in goals}
    checked_today = {lg.habit_id for lg in logs if lg.checkin_date == today}

    todo = sorted(
        [t for t in tasks if t.status != "done"],
        key=lambda t: (t.priority, t.due_date or date.max),
    )
    overdue = [t for t in todo if t.due_date and t.due_date < today]
    done_week = [
        t for t in tasks if t.completed_at and t.completed_at.date() >= week_ago
    ]
    week_logs = [lg for lg in logs if lg.checkin_date >= week_ago]

    mood_avg = round(sum(j.mood for j in journals) / len(journals), 1) if journals else 0.0
    energy_avg = round(sum(j.energy for j in journals) / len(journals), 1) if journals else 0.0

    habit_payload = []
    for h in habits:
        recent = sorted(
            [lg.checkin_date for lg in logs if lg.habit_id == h.id and lg.checkin_date >= week_ago]
        )
        habit_payload.append(
            {
                "id": h.id,
                "name": h.name,
                "domain": h.domain,
                "icon": h.icon,
                "streak": h.streak,
                "best_streak": h.best_streak,
                "checked_today": h.id in checked_today,
                "week_count": len(recent),
                "target_per_week": h.target_per_week,
            }
        )

    return {
        "today": today.isoformat(),
        "weekday": WEEKDAYS[today.weekday()],
        "message": message,
        "user": {"name": user.name, "motto": user.motto, "xp": user.xp, "level": user.level},
        "level": level_info(user.xp),
        "streak": compute_streak(db),
        "today_stats": today_stats(db),
        "radar": radar_scores(db),
        "weekly": weekly_series(db),
        "tasks_todo": [
            {
                "id": t.id,
                "title": t.title,
                "priority": t.priority,
                "domain": t.domain,
                "due_date": t.due_date.isoformat() if t.due_date else None,
                "goal": goal_map.get(t.goal_id, ""),
                "overdue": bool(t.due_date and t.due_date < today),
            }
            for t in todo[:12]
        ],
        "overdue_count": len(overdue),
        "done_week": len(done_week),
        "goals": [
            {
                "id": g.id,
                "title": g.title,
                "domain": g.domain,
                "progress": g.progress,
                "target_date": g.target_date.isoformat() if g.target_date else None,
            }
            for g in goals
        ],
        "habits": habit_payload,
        "week_checkins": len(week_logs),
        "journals": [
            {
                "date": j.created_at.strftime("%m-%d"),
                "title": j.title,
                "mood": j.mood,
                "energy": j.energy,
                "excerpt": j.content[:120],
            }
            for j in journals[:5]
        ],
        "mood_avg": mood_avg,
        "energy_avg": energy_avg,
    }
