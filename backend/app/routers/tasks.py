"""任务接口：完成动作会触发 XP、目标进度、以及 Agent 事件链。"""
from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..agents import bulk
from ..agents.orchestrator import dispatch
from ..agents.parser import parse_task
from ..agents.stats import add_xp, sync_goal_progress
from ..database import get_db
from ..models import Goal, Task
from ..schemas import (
    BulkCreateIn,
    BulkCreateOut,
    BulkItemOut,
    BulkParseIn,
    BulkParseOut,
    Envelope,
    TaskCompleteResult,
    TaskCreate,
    TaskOut,
    TaskParseRequest,
    TaskParseResult,
    TaskUpdate,
)
from .common import ok

router = APIRouter(prefix="/tasks", tags=["tasks"])


@router.get("", response_model=Envelope[list[TaskOut]])
def list_tasks(
    status: str | None = Query(default=None),
    domain: str | None = Query(default=None),
    goal_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
):
    stmt = select(Task).order_by(Task.status, Task.priority, Task.due_date)
    if status:
        stmt = stmt.where(Task.status == status)
    if domain:
        stmt = stmt.where(Task.domain == domain)
    if goal_id:
        stmt = stmt.where(Task.goal_id == goal_id)
    tasks = db.scalars(stmt).all()
    return ok([TaskOut.model_validate(t) for t in tasks])


@router.post("", response_model=Envelope[TaskOut])
def create_task(body: TaskCreate, db: Session = Depends(get_db)):
    if body.goal_id and not db.get(Goal, body.goal_id):
        raise HTTPException(status_code=404, detail="关联的目标不存在")
    task = Task(**body.model_dump())
    db.add(task)
    db.commit()
    db.refresh(task)
    return ok(TaskOut.model_validate(task), "任务已创建")


@router.post("/parse", response_model=Envelope[TaskParseResult])
def parse_task_text(body: TaskParseRequest):
    """把一句话解析成结构化任务（正则优先，LLM 兜底），不落库。"""
    data = parse_task(body.text)
    return ok(TaskParseResult(**data), "解析完成")


@router.post("/bulk-parse", response_model=Envelope[BulkParseOut])
def bulk_parse(body: BulkParseIn, db: Session = Depends(get_db)):
    """粘贴多行文本，逐行解析成任务预览。不落库，先给用户看。"""
    existing = list(db.scalars(select(Task)).all())
    data = bulk.parse_bulk(body.text, existing, use_llm=body.use_llm)
    out = BulkParseOut(
        items=[BulkItemOut(**item) for item in data["items"]],
        total=data["total"],
        duplicates=data["duplicates"],
        skipped=data["skipped"],
    )
    if not out.total:
        msg = "没解析出任何任务，检查一下是不是空行或者全是符号"
    else:
        msg = f"解析出 {out.total} 条"
        if out.duplicates:
            msg += f"，其中 {out.duplicates} 条可能重复"
    return ok(out, msg)


@router.post("/bulk", response_model=Envelope[BulkCreateOut])
def bulk_create(body: BulkCreateIn, db: Session = Depends(get_db)):
    """确认后批量落库。默认跳过和已有任务重复的，避免一次贴两遍就建两份。"""
    existing_titles = {bulk._norm(t.title) for t in db.scalars(select(Task)).all()}
    created: list[Task] = []
    skipped = 0
    for item in body.items[:100]:
        key = bulk._norm(item.title)
        if not body.allow_duplicate and key in existing_titles:
            skipped += 1
            continue
        due = None
        if item.due_date:
            try:
                due = date.fromisoformat(item.due_date[:10])
            except ValueError:
                due = None
        task = Task(
            title=item.title.strip()[:160],
            domain=item.domain,
            priority=item.priority,
            due_date=due,
            xp_reward=item.xp_reward,
            status="todo",
        )
        db.add(task)
        created.append(task)
        existing_titles.add(key)
    db.commit()
    for t in created:
        db.refresh(t)
    msg = f"建了 {len(created)} 条" + (f"，跳过 {skipped} 条重复" if skipped else "")
    return ok(
        BulkCreateOut(created=len(created), skipped=skipped, tasks=[TaskOut.model_validate(t) for t in created]),
        msg,
    )


@router.patch("/{task_id}", response_model=Envelope[TaskOut])
def update_task(task_id: int, body: TaskUpdate, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    old_goal = task.goal_id
    data = body.model_dump(exclude_unset=True)

    if data.get("status") == "done" and task.status != "done":
        data["completed_at"] = datetime.now()
        add_xp(db, task.xp_reward)
    elif data.get("status") in ("todo", "doing") and task.status == "done":
        data["completed_at"] = None

    for k, v in data.items():
        setattr(task, k, v)
    db.commit()
    db.refresh(task)
    sync_goal_progress(db, task.goal_id)
    if old_goal and old_goal != task.goal_id:
        sync_goal_progress(db, old_goal)
    return ok(TaskOut.model_validate(task), "任务已更新")


@router.post("/{task_id}/complete", response_model=Envelope[TaskCompleteResult])
def complete_task(task_id: int, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    if task.status == "done":
        out = TaskCompleteResult(
            task=TaskOut.model_validate(task),
            xp_gained=0,
            level_up=False,
            new_level=0,
            total_xp=0,
            agent_output="该任务已完成过，未重复计入 XP。",
            agent_code="",
        )
        return ok(out, "任务已完成（幂等）")

    task.status = "done"
    task.completed_at = datetime.now()
    db.commit()
    db.refresh(task)

    user, level_up, new_level = add_xp(db, task.xp_reward)
    sync_goal_progress(db, task.goal_id)

    runs = dispatch(
        db,
        "task.completed",
        f"完成任务：{task.title}",
        {"task_id": task.id, "title": task.title, "domain": task.domain, "xp": task.xp_reward},
    )
    feedback = runs[0].output_text if runs else ""
    agent_code = runs[0].agent_code if runs else ""

    out = TaskCompleteResult(
        task=TaskOut.model_validate(task),
        xp_gained=task.xp_reward,
        level_up=level_up,
        new_level=new_level,
        total_xp=user.xp,
        agent_output=feedback,
        agent_code=agent_code,
    )
    return ok(out, f"+{task.xp_reward} XP")


@router.delete("/{task_id}", response_model=Envelope[dict])
def delete_task(task_id: int, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    goal_id = task.goal_id
    db.delete(task)
    db.commit()
    sync_goal_progress(db, goal_id)
    return ok({"deleted": task_id}, "任务已删除")


@router.get("/today", response_model=Envelope[list[TaskOut]])
def today_tasks(db: Session = Depends(get_db)):
    tasks = db.scalars(
        select(Task)
        .where(Task.status != "done")
        .where((Task.due_date == date.today()) | (Task.due_date.is_(None)))
        .order_by(Task.priority)
    ).all()
    return ok([TaskOut.model_validate(t) for t in tasks])
