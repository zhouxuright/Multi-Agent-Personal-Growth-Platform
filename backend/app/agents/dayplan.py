"""时间块排程：把任务放进具体时段，而不是只留一个「今天要做」的清单。

清单和日程解决的是两个不同问题。清单回答「有哪些事」，日程回答
「几点做哪件」——后者才会跟真实的会议、吃饭、精力曲线撞上。
没有日程的时候，10 条待办看起来都能今天做完；排进时间轴才发现只有 4 小时空档。

三件事：

1. `auto_plan()` 按优先级把任务填进空档，填不下的老实说填不下。
2. `conflicts()` 找时间重叠——两个块同时占一个时段，物理上做不到。
3. `day_summary()` 给出「排了多少 / 还剩多少空」，让「今天是不是塞太满」有数字。

设计取舍：**不猜任务时长**。系统里没有工时估算，硬编一个「写文档 = 90 分钟」
只是假精度。默认每条按 30 分钟排，用户可以在日视图里直接改，
改完的时长会留在块上，下次排程就知道这个任务实际占多久。
"""
from __future__ import annotations

from datetime import date as date_cls
from datetime import datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Task, TimeBlock

KINDS = ("work", "break", "personal", "routine")
STATUSES = ("planned", "done", "skipped")

DEFAULT_START = "09:00"
DEFAULT_END = "21:00"
DEFAULT_SLOT_MIN = 30
MIN_SLOT_MIN = 10
MAX_SLOT_MIN = 240

# 午饭时段默认空出来。自动排程把任务排到 12:00-13:00，
# 用户第一次看到就会把整个功能关掉。
LUNCH = ("12:00", "13:00")


def parse_hhmm(value: str, fallback: str) -> time:
    """'9:00' / '09:00' / '09:00:00' 都认，认不出来退回默认值。"""
    text = (value or "").strip()
    if not text:
        text = fallback
    parts = text.replace("：", ":").split(":")
    try:
        hour = int(parts[0])
        minute = int(parts[1]) if len(parts) > 1 and parts[1] else 0
    except (ValueError, IndexError):
        parts = fallback.split(":")
        hour, minute = int(parts[0]), int(parts[1])
    hour = max(0, min(23, hour))
    minute = max(0, min(59, minute))
    return time(hour, minute)


def day_window(day: date_cls, start: str, end: str) -> tuple[datetime, datetime]:
    s = datetime.combine(day, parse_hhmm(start, DEFAULT_START))
    e = datetime.combine(day, parse_hhmm(end, DEFAULT_END))
    if e <= s:
        e = s + timedelta(hours=12)
    return s, e


def overlaps(a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime) -> bool:
    """半开区间相交。相邻不算重叠：09:00-10:00 和 10:00-11:00 可以共存。"""
    return a_start < b_end and b_start < a_end


def blocks_of(db: Session, day: date_cls) -> list[TimeBlock]:
    start = datetime.combine(day, time.min)
    end = start + timedelta(days=1)
    return list(
        db.scalars(
            select(TimeBlock)
            .where(TimeBlock.start_at < end, TimeBlock.end_at > start)
            .order_by(TimeBlock.start_at.asc())
        ).all()
    )


def find_conflict(
    db: Session, start_at: datetime, end_at: datetime, exclude_id: int | None = None
) -> TimeBlock | None:
    """返回第一个和给定区间重叠的块。没有则 None。"""
    rows = db.scalars(
        select(TimeBlock).where(TimeBlock.start_at < end_at, TimeBlock.end_at > start_at)
    ).all()
    for row in rows:
        if exclude_id is not None and row.id == exclude_id:
            continue
        return row
    return None


def conflicts(blocks: list[TimeBlock]) -> list[dict]:
    """两两找重叠。块数量是一天几十个，O(n²) 够用且不必引入扫描线。"""
    out: list[dict] = []
    for i, a in enumerate(blocks):
        for b in blocks[i + 1 :]:
            if overlaps(a.start_at, a.end_at, b.start_at, b.end_at):
                out.append(
                    {
                        "a_id": a.id,
                        "b_id": b.id,
                        "a_title": a.title,
                        "b_title": b.title,
                        "at": max(a.start_at, b.start_at).isoformat(timespec="minutes"),
                        "minutes": int(
                            (min(a.end_at, b.end_at) - max(a.start_at, b.start_at)).total_seconds() // 60
                        ),
                    }
                )
    return out


def free_gaps(
    day: date_cls,
    window_start: datetime,
    window_end: datetime,
    busy: list[TimeBlock],
    skip_lunch: bool = True,
) -> list[tuple[datetime, datetime]]:
    """把一天切成空闲段。已占用的块和午饭时段都挖掉。"""
    blockers = [(b.start_at, b.end_at) for b in busy]
    if skip_lunch:
        lunch_s = datetime.combine(day, parse_hhmm(LUNCH[0], "12:00"))
        lunch_e = datetime.combine(day, parse_hhmm(LUNCH[1], "13:00"))
        if lunch_e > window_start and lunch_s < window_end:
            blockers.append((lunch_s, lunch_e))

    blockers.sort()
    gaps: list[tuple[datetime, datetime]] = []
    cursor = window_start
    for b_start, b_end in blockers:
        if b_end <= cursor:
            continue
        if b_start > cursor:
            gaps.append((cursor, min(b_start, window_end)))
        cursor = max(cursor, b_end)
        if cursor >= window_end:
            break
    if cursor < window_end:
        gaps.append((cursor, window_end))
    return [(s, e) for s, e in gaps if (e - s).total_seconds() >= 60]


def candidates(db: Session, day: date_cls, horizon: int = 3, limit: int = 20) -> list[Task]:
    """今天值得排的任务。

    范围是「今天到期 + 已逾期 + horizon 天内到期 + 没定日期但标了 P1/P2」。
    只看今天到期会掉进一个坑：每件事都等到到期那天才做，
    于是每天都只剩救火。提前几天排，才有余量处理意外。
    """
    horizon = max(0, min(horizon, 14))
    until = day + timedelta(days=horizon)
    rows = db.scalars(
        select(Task)
        .where(
            Task.status != "done",
            (Task.due_date <= until)
            | ((Task.due_date.is_(None)) & (Task.priority <= 2)),
        )
        .order_by(
            Task.priority.asc(),
            # MySQL 不支持 NULLS LAST，用布尔列代替：False(0) 排前面
            Task.due_date.is_(None).asc(),
            Task.due_date.asc(),
            Task.id.asc(),
        )
        .limit(max(1, min(limit, 50)))
    ).all()
    return list(rows)


def _reason(task: Task, day: date_cls) -> str:
    """为什么把它排在这个位置。用户看一眼就知道排序靠不靠谱。"""
    if task.due_date and task.due_date < day:
        return f"逾期 {(day - task.due_date).days} 天，先清掉"
    if task.due_date == day:
        return "今天到期"
    if task.due_date and task.due_date > day:
        return f"{(task.due_date - day).days} 天后到期，提前做"
    if task.priority == 1:
        return "最高优先级，且没定日期"
    if task.priority == 2:
        return "标了重要，且没定日期"
    return "普通优先级"


def auto_plan(
    db: Session,
    day: date_cls,
    start: str = DEFAULT_START,
    end: str = DEFAULT_END,
    slot_min: int = DEFAULT_SLOT_MIN,
    skip_lunch: bool = True,
    limit: int = 12,
    horizon: int = 3,
    replace_auto: bool = True,
) -> dict:
    """把候选任务填进空档。

    `replace_auto=True` 会先删掉当天自动排出来的块再重排——
    否则连点两次「自动排」会得到两套重叠的日程。
    """
    slot_min = max(MIN_SLOT_MIN, min(MAX_SLOT_MIN, int(slot_min)))
    if replace_auto:
        old = [b for b in blocks_of(db, day) if b.source == "auto"]
        for b in old:
            db.delete(b)
        db.flush()

    window_start, window_end = day_window(day, start, end)
    busy = blocks_of(db, day)
    # 已经排进今天的任务不再重复排
    scheduled_task_ids = {b.task_id for b in busy if b.task_id}
    gaps = free_gaps(day, window_start, window_end, busy, skip_lunch)

    todo = [t for t in candidates(db, day, horizon=horizon, limit=limit * 2) if t.id not in scheduled_task_ids]
    created: list[TimeBlock] = []
    unscheduled: list[dict] = []
    gap_idx = 0
    cursor = gaps[0][0] if gaps else None

    for task in todo:
        if len(created) >= limit:
            unscheduled.append({"task_id": task.id, "title": task.title, "reason": "超出本次排程条数上限"})
            continue
        placed = False
        while gap_idx < len(gaps):
            gap_start, gap_end = gaps[gap_idx]
            if cursor is None or cursor < gap_start:
                cursor = gap_start
            slot_end = cursor + timedelta(minutes=slot_min)
            if slot_end <= gap_end:
                block = TimeBlock(
                    task_id=task.id,
                    title=task.title,
                    start_at=cursor,
                    end_at=slot_end,
                    kind="work",
                    note=_reason(task, day),
                    status="planned",
                    source="auto",
                )
                db.add(block)
                created.append(block)
                cursor = slot_end
                placed = True
                break
            # 这个空档放不下，换下一个
            gap_idx += 1
            cursor = gaps[gap_idx][0] if gap_idx < len(gaps) else None
        if not placed:
            unscheduled.append(
                {
                    "task_id": task.id,
                    "title": task.title,
                    "reason": f"没有连续 {slot_min} 分钟的空档了",
                }
            )

    db.commit()
    for b in created:
        db.refresh(b)
    return {
        "date": day.isoformat(),
        "slot_min": slot_min,
        "horizon": horizon,
        "created": len(created),
        "blocks": created,
        "unscheduled": unscheduled[:10],
        "window": {"start": start, "end": end},
    }


def day_summary(db: Session, day: date_cls, start: str = DEFAULT_START, end: str = DEFAULT_END) -> dict:
    """一天排得满不满。`free_min` 只算窗口内的空档，不算窗口外。"""
    blocks = blocks_of(db, day)
    window_start, window_end = day_window(day, start, end)
    window_min = int((window_end - window_start).total_seconds() // 60)

    inside = [b for b in blocks if overlaps(b.start_at, b.end_at, window_start, window_end)]
    planned_min = sum(
        int((min(b.end_at, window_end) - max(b.start_at, window_start)).total_seconds() // 60) for b in inside
    )
    work_min = sum(
        int((min(b.end_at, window_end) - max(b.start_at, window_start)).total_seconds() // 60)
        for b in inside
        if b.kind == "work"
    )
    gaps = free_gaps(day, window_start, window_end, inside, skip_lunch=False)
    free_min = sum(int((e - s).total_seconds() // 60) for s, e in gaps)
    done = sum(1 for b in blocks if b.status == "done")

    return {
        "date": day.isoformat(),
        "blocks": blocks,
        "conflicts": conflicts(blocks),
        "window": {"start": start, "end": end, "minutes": window_min},
        "planned_min": planned_min,
        "work_min": work_min,
        "free_min": max(0, free_min),
        "load": round(planned_min / window_min * 100, 1) if window_min else 0.0,
        "done": done,
        "total": len(blocks),
    }
