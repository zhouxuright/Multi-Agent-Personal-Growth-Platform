"""目标接口。"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..agents import goal_plan
from ..agents.orchestrator import emit_event
from ..agents.plan_store import to_out
from ..database import get_db
from ..models import Goal, Task
from ..schemas import Envelope, GoalCreate, GoalDecomposeIn, GoalOut, GoalUpdate, PlanOut
from .common import ok

router = APIRouter(prefix="/goals", tags=["goals"])


def _serialize(goal: Goal, total: int, done: int) -> GoalOut:
    out = GoalOut.model_validate(goal)
    out.task_total = total
    out.task_done = done
    return out


@router.get("", response_model=Envelope[list[GoalOut]])
def list_goals(status: str | None = None, db: Session = Depends(get_db)):
    stmt = select(Goal).order_by(Goal.created_at.desc())
    if status:
        stmt = stmt.where(Goal.status == status)
    goals = db.scalars(stmt).all()
    tasks = db.scalars(select(Task)).all()
    result = []
    for g in goals:
        related = [t for t in tasks if t.goal_id == g.id]
        result.append(_serialize(g, len(related), len([t for t in related if t.status == "done"])))
    return ok(result)


@router.post("/decompose", response_model=Envelope[PlanOut])
def decompose_goal(body: GoalDecomposeIn, db: Session = Depends(get_db)):
    """一句话目标 → 待确认的计划卡（目标 + 任务 + 习惯）。

    只生成计划，不动数据；用户点确认后走 `POST /plans/{id}/execute` 一次性落地，
    不满意可以整份撤销，不会留下半拉子目标。
    """
    try:
        plan = goal_plan.decompose(
            db,
            body.title,
            domain=body.domain,
            target_date=body.target_date.isoformat() if body.target_date else None,
            use_llm=body.use_llm,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ok(to_out(plan), f"拆成 {len(plan.steps)} 步，确认后一次性创建")


@router.post("", response_model=Envelope[GoalOut])
def create_goal(body: GoalCreate, db: Session = Depends(get_db)):
    goal = Goal(**body.model_dump())
    db.add(goal)
    db.commit()
    db.refresh(goal)
    emit_event(
        db,
        "goal.created",
        f"新目标上线：{goal.title}",
        source="user",
        payload={"goal_id": goal.id, "domain": goal.domain},
    )
    return ok(_serialize(goal, 0, 0), message="目标已创建")


@router.get("/{goal_id}", response_model=Envelope[GoalOut])
def get_goal(goal_id: int, db: Session = Depends(get_db)):
    goal = db.get(Goal, goal_id)
    if not goal:
        raise HTTPException(status_code=404, detail="目标不存在")
    related = db.scalars(select(Task).where(Task.goal_id == goal_id)).all()
    return ok(_serialize(goal, len(related), len([t for t in related if t.status == "done"])))


@router.patch("/{goal_id}", response_model=Envelope[GoalOut])
def update_goal(goal_id: int, body: GoalUpdate, db: Session = Depends(get_db)):
    goal = db.get(Goal, goal_id)
    if not goal:
        raise HTTPException(status_code=404, detail="目标不存在")
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(goal, k, v)
    db.commit()
    db.refresh(goal)
    related = db.scalars(select(Task).where(Task.goal_id == goal_id)).all()
    return ok(_serialize(goal, len(related), len([t for t in related if t.status == "done"])), "目标已更新")


@router.delete("/{goal_id}", response_model=Envelope[dict])
def delete_goal(goal_id: int, db: Session = Depends(get_db)):
    goal = db.get(Goal, goal_id)
    if not goal:
        raise HTTPException(status_code=404, detail="目标不存在")
    db.delete(goal)
    db.commit()
    return ok({"deleted": goal_id}, "目标已删除")
