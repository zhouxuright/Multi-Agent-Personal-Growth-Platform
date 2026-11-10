"""时间块排程接口：日视图、手动排块、自动排程、冲突检查。

和 `/tasks` 的分工：
- tasks  管「有哪些事要做」
- blocks 管「几点做哪件」

两者用 task_id 挂钩，但块不依赖任务存在——午休、通勤这类占位块没有任务。
"""
from datetime import date as date_cls
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..agents import dayplan as dp
from ..database import get_db
from ..models import Task, TimeBlock
from ..schemas import (
    AutoPlanIn,
    AutoPlanOut,
    BlockConflict,
    DayPlanOut,
    DayWindow,
    Envelope,
    TimeBlockCreate,
    TimeBlockOut,
    TimeBlockUpdate,
    UnscheduledTask,
)
from .common import ok

router = APIRouter(prefix="/blocks", tags=["blocks"])


def _parse_day(value: str) -> date_cls:
    if not value:
        return date_cls.today()
    try:
        return date_cls.fromisoformat(value[:10])
    except ValueError as exc:
        raise HTTPException(400, f"日期格式不对：{value}，要 YYYY-MM-DD") from exc


def _to_out(block: TimeBlock) -> TimeBlockOut:
    out = TimeBlockOut.model_validate(block)
    out.minutes = max(0, int((block.end_at - block.start_at).total_seconds() // 60))
    out.time_label = f"{block.start_at:%H:%M}-{block.end_at:%H:%M}"
    return out


def _summary_out(data: dict) -> DayPlanOut:
    return DayPlanOut(
        date=data["date"],
        blocks=[_to_out(b) for b in data["blocks"]],
        conflicts=[BlockConflict(**c) for c in data["conflicts"]],
        window=DayWindow(**data["window"]),
        planned_min=data["planned_min"],
        work_min=data["work_min"],
        free_min=data["free_min"],
        load=data["load"],
        done=data["done"],
        total=data["total"],
    )


@router.get("/day", response_model=Envelope[DayPlanOut])
def day_plan(date: str = "", start: str = "09:00", end: str = "21:00", db: Session = Depends(get_db)):
    """某一天的完整日程：块、冲突、排满程度。"""
    day = _parse_day(date)
    return ok(_summary_out(dp.day_summary(db, day, start, end)))


@router.get("", response_model=Envelope[list[TimeBlockOut]])
def list_blocks(date: str = "", db: Session = Depends(get_db)):
    day = _parse_day(date)
    return ok([_to_out(b) for b in dp.blocks_of(db, day)])


@router.post("", response_model=Envelope[TimeBlockOut])
def create_block(payload: TimeBlockCreate, db: Session = Depends(get_db)):
    if payload.end_at <= payload.start_at:
        raise HTTPException(400, "结束时间必须晚于开始时间")
    if payload.kind not in dp.KINDS:
        raise HTTPException(400, f"未知类型 {payload.kind}，可选 {'/'.join(dp.KINDS)}")
    if payload.status not in dp.STATUSES:
        raise HTTPException(400, f"未知状态 {payload.status}，可选 {'/'.join(dp.STATUSES)}")

    title = payload.title.strip()
    if payload.task_id:
        task = db.get(Task, payload.task_id)
        if task is None:
            raise HTTPException(404, "关联的任务不存在")
        title = title or task.title

    if not payload.force:
        hit = dp.find_conflict(db, payload.start_at, payload.end_at)
        if hit is not None:
            raise HTTPException(
                400,
                f"和「{hit.title}」（{hit.start_at:%H:%M}-{hit.end_at:%H:%M}）时间重叠。"
                "确认要并行的话加 force=true",
            )

    block = TimeBlock(
        task_id=payload.task_id,
        title=title[:120] or "未命名时间块",
        start_at=payload.start_at,
        end_at=payload.end_at,
        kind=payload.kind,
        note=payload.note,
        status=payload.status,
        source="manual",
    )
    db.add(block)
    db.commit()
    db.refresh(block)
    return ok(_to_out(block), f"已排入 {block.start_at:%H:%M}-{block.end_at:%H:%M}")


@router.patch("/{block_id}", response_model=Envelope[TimeBlockOut])
def update_block(block_id: int, payload: TimeBlockUpdate, db: Session = Depends(get_db)):
    block = db.get(TimeBlock, block_id)
    if block is None:
        raise HTTPException(404, "时间块不存在")

    data = payload.model_dump(exclude_unset=True)
    force = bool(data.pop("force", False))
    if "kind" in data and data["kind"] not in dp.KINDS:
        raise HTTPException(400, f"未知类型 {data['kind']}")
    if "status" in data and data["status"] not in dp.STATUSES:
        raise HTTPException(400, f"未知状态 {data['status']}")

    start_at = data.get("start_at", block.start_at)
    end_at = data.get("end_at", block.end_at)
    if end_at <= start_at:
        raise HTTPException(400, "结束时间必须晚于开始时间")

    if ("start_at" in data or "end_at" in data) and not force:
        hit = dp.find_conflict(db, start_at, end_at, exclude_id=block.id)
        if hit is not None:
            raise HTTPException(
                400,
                f"和「{hit.title}」（{hit.start_at:%H:%M}-{hit.end_at:%H:%M}）时间重叠。"
                "确认要并行的话加 force=true",
            )

    for key, value in data.items():
        setattr(block, key, value)
    db.commit()
    db.refresh(block)
    return ok(_to_out(block), "已更新")


@router.delete("/{block_id}", response_model=Envelope[dict])
def delete_block(block_id: int, db: Session = Depends(get_db)):
    block = db.get(TimeBlock, block_id)
    if block is None:
        raise HTTPException(404, "时间块不存在")
    db.delete(block)
    db.commit()
    return ok({"deleted": block_id}, "已删除")


@router.post("/auto-plan", response_model=Envelope[AutoPlanOut])
def auto_plan(payload: AutoPlanIn, db: Session = Depends(get_db)):
    """按优先级把今天该做的任务填进空档。排不下的会列在 unscheduled 里。"""
    day = _parse_day(payload.date)
    result = dp.auto_plan(
        db,
        day,
        start=payload.start,
        end=payload.end,
        slot_min=payload.slot_min,
        skip_lunch=payload.skip_lunch,
        limit=payload.limit,
        horizon=payload.horizon,
        replace_auto=payload.replace_auto,
    )
    out = AutoPlanOut(
        date=result["date"],
        slot_min=result["slot_min"],
        created=result["created"],
        blocks=[_to_out(b) for b in result["blocks"]],
        unscheduled=[UnscheduledTask(**u) for u in result["unscheduled"]],
        window=DayWindow(start=payload.start, end=payload.end),
    )
    if not out.created:
        msg = "没有可排的任务，或今天已经没有空档"
    else:
        msg = f"排了 {out.created} 条"
        if out.unscheduled:
            msg += f"，还有 {len(out.unscheduled)} 条排不下"
    return ok(out, msg)


@router.post("/clear-auto", response_model=Envelope[dict])
def clear_auto(date: str = "", db: Session = Depends(get_db)):
    """一键清掉当天自动排出来的块。手动排的不动。"""
    day = _parse_day(date)
    blocks = [b for b in dp.blocks_of(db, day) if b.source == "auto"]
    for b in blocks:
        db.delete(b)
    db.commit()
    return ok({"deleted": len(blocks)}, f"已清掉 {len(blocks)} 个自动排程块" if blocks else "当天没有自动排程")


@router.post("/{block_id}/done", response_model=Envelope[TimeBlockOut])
def finish_block(block_id: int, db: Session = Depends(get_db)):
    """标记做完。顺手把关联任务也标完成——块做完了任务还没做，只说明数据不一致。"""
    block = db.get(TimeBlock, block_id)
    if block is None:
        raise HTTPException(404, "时间块不存在")
    block.status = "done"
    note = "已标记完成"
    if block.task_id:
        task = db.get(Task, block.task_id)
        if task is not None and task.status != "done":
            task.status = "done"
            task.completed_at = datetime.now()
            note = "已完成，关联任务一并标记"
    db.commit()
    db.refresh(block)
    return ok(_to_out(block), note)
