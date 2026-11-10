"""统计计算：等级、连续天数、五维雷达、周趋势、目标进度。"""
import logging
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Goal, Habit, HabitLog, Journal, Task, User
from ..tenancy import current_user_id
from .registry import DOMAIN_COLORS, DOMAIN_LABELS, LEVEL_NAMES

XP_PER_LEVEL = 200
DOMAINS = ["knowledge", "health", "efficiency", "finance", "mind"]


def sync_goal_progress(db: Session, goal_id: int | None) -> None:
    """按任务完成率刷新目标进度，全部完成时自动收口。

    这里是唯一实现：REST 接口和 Agent 工具都调它。
    之前两处各写一份，一处 round 一处截断、一处会关闭目标一处不会，
    导致「点按钮完成」和「让 Agent 完成」得到的进度不一样。
    """
    if not goal_id:
        return
    goal = db.get(Goal, goal_id)
    if not goal:
        return
    total = db.scalar(select(func.count(Task.id)).where(Task.goal_id == goal_id)) or 0
    if not total:
        return
    done = (
        db.scalar(
            select(func.count(Task.id)).where(
                Task.goal_id == goal_id, Task.status == "done"
            )
        )
        or 0
    )
    goal.progress = int(round(done / total * 100))
    if goal.progress >= 100:
        goal.status = "done"
    db.commit()


def level_info(xp: int) -> dict:
    level = max(1, xp // XP_PER_LEVEL + 1)
    xp_in_level = xp % XP_PER_LEVEL
    name = LEVEL_NAMES[min(level - 1, len(LEVEL_NAMES) - 1)]
    return {
        "level": level,
        "level_name": name,
        "xp": xp,
        "xp_in_level": xp_in_level,
        "xp_for_next": XP_PER_LEVEL,
        "progress": int(xp_in_level / XP_PER_LEVEL * 100),
    }


def compute_streak(db: Session) -> int:
    """连续活跃天数：打卡 / 完成任务 / 写日志 任一天有动作即算活跃。

    本地单用户项目，不再保留 `user_id` 形参——之前留着一个从未使用的参数，
    调用方以为传了就会按用户过滤，实际是全局统计。
    """
    days: set[date] = set()

    for d in db.scalars(select(HabitLog.checkin_date)):
        if d:
            days.add(d)
    for ts in db.scalars(select(Task.completed_at).where(Task.completed_at.is_not(None))):
        if ts:
            days.add(ts.date())
    for ts in db.scalars(select(Journal.created_at)):
        if ts:
            days.add(ts.date())

    if not days:
        return 0

    today = date.today()
    cursor = today if today in days else today - timedelta(days=1)
    streak = 0
    while cursor in days:
        streak += 1
        cursor -= timedelta(days=1)
    return streak


def _ratio(part: int, total: int) -> float:
    return part / total if total else 0.0


def radar_scores(db: Session) -> list[dict]:
    today = date.today()
    week_ago = today - timedelta(days=6)
    result: list[dict] = []

    all_tasks = db.scalars(select(Task)).all()
    all_goals = db.scalars(select(Goal).where(Goal.status == "active")).all()
    all_habits = db.scalars(select(Habit)).all()
    week_logs = db.scalars(select(HabitLog).where(HabitLog.checkin_date >= week_ago)).all()
    journals_14d = db.scalars(
        select(Journal).where(Journal.created_at >= datetime.combine(today - timedelta(days=13), datetime.min.time()))
    ).all()

    for domain in DOMAINS:
        tasks = [t for t in all_tasks if t.domain == domain]
        done = len([t for t in tasks if t.status == "done"])
        completion = _ratio(done, len(tasks))

        goals = [g for g in all_goals if g.domain == domain]
        goal_prog = _ratio(sum(g.progress for g in goals), len(goals) * 100) if goals else 0.0

        if domain == "mind":
            habit_rate = min(len(journals_14d) / 7, 1.0)
            score = 18 + completion * 27 + goal_prog * 20 + habit_rate * 35
        else:
            habits = [h for h in all_habits if h.domain == domain]
            # 分子必须只数本领域的打卡。之前用的是「全部领域 7 天打卡总数」，
            # 分母却是「本领域习惯数 × 7」，等于把跑步的打卡算进了阅读的达成率，
            # 结果是每个领域都被拉满（实测知识域只有 4/7 却拿到 96 分）。
            own_ids = {h.id for h in habits}
            own_logs = [lg for lg in week_logs if lg.habit_id in own_ids]
            habit_rate = min(_ratio(len(own_logs), len(habits) * 7), 1.0) if habits else 0.0
            score = 18 + completion * 34 + goal_prog * 26 + habit_rate * 22

        result.append(
            {
                "domain": domain,
                "label": DOMAIN_LABELS[domain],
                "score": int(max(5, min(100, round(score)))),
                "color": DOMAIN_COLORS[domain],
            }
        )
    return result


def weekly_series(db: Session) -> list[dict]:
    """近 7 天 XP 与完成任务数。"""
    today = date.today()
    out: list[dict] = []
    weekdays = ["一", "二", "三", "四", "五", "六", "日"]

    done_tasks = db.scalars(select(Task).where(Task.completed_at.is_not(None))).all()
    logs = db.scalars(select(HabitLog)).all()

    for i in range(6, -1, -1):
        d = today - timedelta(days=i)
        day_tasks = [t for t in done_tasks if t.completed_at and t.completed_at.date() == d]
        day_logs = [lg for lg in logs if lg.checkin_date == d]
        xp = sum(t.xp_reward for t in day_tasks) + len(day_logs) * 10
        out.append(
            {
                "day": f"周{weekdays[d.weekday()]}",
                "date": d.isoformat(),
                "xp": xp,
                "tasks": len(day_tasks),
            }
        )
    return out


def today_stats(db: Session) -> dict:
    today = date.today()
    tasks_total = db.scalar(select(func.count(Task.id))) or 0
    tasks_done_today = db.scalar(
        select(func.count(Task.id)).where(
            Task.completed_at.is_not(None), func.date(Task.completed_at) == today
        )
    ) or 0
    habits_total = db.scalar(select(func.count(Habit.id))) or 0
    habits_done = db.scalar(
        select(func.count(HabitLog.id)).where(HabitLog.checkin_date == today)
    ) or 0
    journal_written = bool(
        db.scalar(select(func.count(Journal.id)).where(func.date(Journal.created_at) == today))
    )

    # 今天「该做」的任务：今天到期的未完成 + 已逾期的未完成 + 今天已完成的。
    # 之前的分母是全部历史任务（含几个月前就做完的），
    # 于是今天做完 1 件事在 14 条历史任务里只值 2 分，焦点分永远起不来。
    planned = db.scalar(
        select(func.count(Task.id)).where(
            Task.status != "done",
            Task.due_date.is_not(None),
            Task.due_date <= today,
        )
    ) or 0
    planned += tasks_done_today

    # 今日焦点分：任务完成 + 习惯完成 + 复盘，加权
    habit_part = _ratio(habits_done, habits_total) * 45 if habits_total else 0
    # 今天本来就没有该做的事，不扣任务分（不欠账就是达标）
    task_part = (_ratio(tasks_done_today, planned) if planned else 1.0) * 35
    journal_part = 20 if journal_written else 0
    focus = int(round(habit_part + task_part + journal_part))

    return {
        "tasks_total": tasks_total,
        "tasks_done": tasks_done_today,
        "tasks_planned": planned,
        "habits_total": habits_total,
        "habits_done": habits_done,
        "focus_score": max(0, min(100, focus)),
        "journal_written": journal_written,
    }


def get_user(db: Session) -> User:
    """当前用户。有上下文就用上下文，没有才退回 1 号。

    退回 1 号不是偷懒：seed、迁移脚本这些确实没有请求上下文，
    而它们本来就该操作种子数据。但**有上下文时必须用上下文**——
    否则新注册的用户调 `/users/me` 会看到 1 号的昵称和等级，
    XP 也会加到别人头上。

    注意 `User` 不在 `TENANT_MODELS` 里，所以 `db.get` 不会被租户过滤器拦截，
    按 uid 取是安全的。
    """
    uid = current_user_id()
    if uid is not None:
        user = db.get(User, uid)
        if user is not None:
            return user
        # uid 有值但用户不存在：正常情况下走不到这里（令牌校验会先 401）。
        # 真走到了说明令牌指向一个已删除的账号，退回 1 号并留痕，
        # 总比让调用方拿到 None 然后 AttributeError 强。
        logging.getLogger("lifeos.stats").warning("uid=%s 不存在，退回 1 号用户", uid)

    user = db.get(User, 1)
    if user is None:
        user = User(id=1)
        db.add(user)
        db.commit()
        db.refresh(user)
    return user


def add_xp(db: Session, amount: int) -> tuple[User, bool, int]:
    """增加 XP，返回 (user, 是否升级, 新等级)。"""
    user = get_user(db)
    old_level = max(1, user.xp // XP_PER_LEVEL + 1)
    user.xp = max(0, user.xp + amount)
    new_level = max(1, user.xp // XP_PER_LEVEL + 1)
    user.level = new_level
    db.commit()
    db.refresh(user)
    return user, new_level > old_level, new_level
