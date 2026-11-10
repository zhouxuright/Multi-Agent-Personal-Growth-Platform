"""习惯接口：打卡会更新 streak 并触发健康管家事件。"""
from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..agents.orchestrator import dispatch
from ..agents.stats import add_xp
from ..database import get_db
from ..models import Habit, HabitLog
from ..schemas import CheckinResult, Envelope, HabitCreate, HabitOut
from .common import ok

router = APIRouter(prefix="/habits", tags=["habits"])

CHECKIN_XP = 10


def _serialize(habit: Habit, logs: list[HabitLog]) -> HabitOut:
    today = date.today()
    week_start = today - timedelta(days=6)
    day_set = {lg.checkin_date for lg in logs if lg.habit_id == habit.id}
    out = HabitOut.model_validate(habit)
    out.checked_today = today in day_set
    out.week_days = [(week_start + timedelta(days=i)) in day_set for i in range(7)]
    return out


@router.get("", response_model=Envelope[list[HabitOut]])
def list_habits(db: Session = Depends(get_db)):
    habits = db.scalars(select(Habit).order_by(Habit.id)).all()
    logs = db.scalars(select(HabitLog)).all()
    return ok([_serialize(h, logs) for h in habits])


@router.post("", response_model=Envelope[HabitOut])
def create_habit(body: HabitCreate, db: Session = Depends(get_db)):
    habit = Habit(**body.model_dump())
    db.add(habit)
    db.commit()
    db.refresh(habit)
    return ok(_serialize(habit, []), "习惯已创建")


@router.post("/{habit_id}/checkin", response_model=Envelope[CheckinResult])
def checkin(
    habit_id: int,
    note: str = Query(default=""),
    db: Session = Depends(get_db),
):
    habit = db.get(Habit, habit_id)
    if not habit:
        raise HTTPException(status_code=404, detail="习惯不存在")

    today = date.today()
    exists = db.scalar(
        select(HabitLog).where(HabitLog.habit_id == habit_id, HabitLog.checkin_date == today)
    )
    if exists:
        logs = db.scalars(select(HabitLog).where(HabitLog.habit_id == habit_id)).all()
        out = CheckinResult(
            habit=_serialize(habit, logs),
            xp_gained=0,
            streak=habit.streak,
            agent_output="今天已经打过卡了，连续天数保持不变。",
        )
        return ok(out, "今日已打卡（幂等）")

    db.add(HabitLog(habit_id=habit_id, checkin_date=today, note=note))
    habit.total_checkins += 1
    habit.streak = habit.streak + 1 if habit.last_checkin == today - timedelta(days=1) else 1
    habit.best_streak = max(habit.best_streak, habit.streak)
    habit.last_checkin = today
    db.commit()
    db.refresh(habit)

    add_xp(db, CHECKIN_XP)
    runs = dispatch(
        db,
        "habit.checkin",
        f"习惯打卡：{habit.name}（连续 {habit.streak} 天）",
        {"habit_id": habit.id, "name": habit.name, "streak": habit.streak},
    )

    logs = db.scalars(select(HabitLog).where(HabitLog.habit_id == habit_id)).all()
    out = CheckinResult(
        habit=_serialize(habit, logs),
        xp_gained=CHECKIN_XP,
        streak=habit.streak,
        agent_output=runs[0].output_text if runs else "",
    )
    return ok(out, f"+{CHECKIN_XP} XP · 连续 {habit.streak} 天")


@router.get("/{habit_id}/logs", response_model=Envelope[list[dict]])
def habit_logs(habit_id: int, db: Session = Depends(get_db)):
    if not db.get(Habit, habit_id):
        raise HTTPException(status_code=404, detail="习惯不存在")
    logs = db.scalars(
        select(HabitLog)
        .where(HabitLog.habit_id == habit_id)
        .order_by(HabitLog.checkin_date.desc())
        .limit(60)
    ).all()
    return ok(
        [
            {"date": lg.checkin_date.isoformat(), "note": lg.note, "id": lg.id}
            for lg in logs
        ]
    )


@router.delete("/{habit_id}", response_model=Envelope[dict])
def delete_habit(habit_id: int, db: Session = Depends(get_db)):
    habit = db.get(Habit, habit_id)
    if not habit:
        raise HTTPException(status_code=404, detail="习惯不存在")
    db.delete(habit)
    db.commit()
    return ok({"deleted": habit_id}, "习惯已删除")
