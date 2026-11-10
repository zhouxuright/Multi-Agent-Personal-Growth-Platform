"""主动访谈：从数据缺口生成问题，用户点一下就把缺口补上。

## 和「主动推送」的区别

平台已有 `proactive.py`，但那是**通知**：告诉你有 3 个任务逾期，你看到、关掉，
然后什么也没变。下一次它还会推同样的话，因为你没做错什么，只是没做任何事。

访谈把「发现问题」和「修正数据」压进同一个动作：问题下面直接给 2~3 个按钮，
每个按钮绑一个真实写入动作，点一下这件事就闭环了。
**「主动」只有在能省掉一次操作时才有价值**，否则就是骚扰。

## 缺口从哪来

不靠模型猜，全部从数据里算出来，每条都带 `why`（凭什么问）：

| 缺口 | 判据 | 为什么值得问 |
|---|---|---|
| `goal_no_task` | 目标下 0 个任务 | 目标不落到任务上等于许愿 |
| `habit_broken` | 连续 ≥3 天没打卡 | 连续性已经破了，降频比硬撑可持续 |
| `task_overdue` | 逾期 ≥3 个 | 债务堆积，需要一次集中决策 |
| `no_journal` | 7 天没有日志 | 数据断了，复盘没有素材 |
| `domain_idle` | 某领域 30 天零动作 | 雷达有一个角是死的 |
| `mood_low` | 最近 3 条日志情绪均值 ≤2 | 该降负载了，不是该加压 |
| `goal_risk` | 按当前速率到期完不成 | 截止日形同虚设 |
| `memory_empty` | 记忆库为空 | 冷启动，Agent 对用户一无所知 |

## 三条设计约束

1. **同一主体不重复问**。去重键是 `(kind, subject)`，`subject` 形如 `habit:3`。
   用户点了「先放着」，这个缺口在 `snooze_until` 之前不再生成。
   并发下这条约束靠 `_REFRESH_LOCK` 保证：`refresh()` 是「查有没有 pending →
   没有就插入」，两个请求同时查都会说「没有」，然后各插一条。开发模式下 React
   StrictMode 会把 effect 跑两遍，正好稳定触发。加锁之外还留了一道事后去重，
   因为锁只管本进程，多开一个 worker 就又漏了。
2. **缺口消失就自动作废**。用户自己把任务清了，那条 pending 问题必须变成 `expired`，
   否则第二天还挂着一个已经不存在的问题——那是最伤信任的一种 bug。
3. **选项只存展示字段，动作映射写在代码里**。不把可执行 payload 存进库，
   因为那等于让数据库能驱动写操作，一条被改过的行就能绕过所有业务校验。
"""
from __future__ import annotations

import threading
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Goal, Habit, HabitLog, InterviewGap, Journal, Memory, Task
from . import memory as mem
from .registry import DOMAIN_LABELS
from .stats import sync_goal_progress

# 点「先放着」的默认静默天数
SNOOZE_DAYS = 7
# 领域完全没动作多少天算缺口
QUIET_DAYS = 30
# 情绪低于等于这个值算偏低（1~5 量表）
MOOD_LOW = 2

# refresh() 的「查完再插」必须串行，否则并发下同一主体会插出两条 pending。
# 本应用是单进程自用，进程内锁就够；多 worker 场景由 `_collapse_dupes` 兜底。
_REFRESH_LOCK = threading.Lock()

DOMAINS = ("knowledge", "health", "efficiency", "finance", "mind")

# 目标拆解模板。按领域给，不给通用模板——
# 「拆成 3 个任务」如果不带领域语义，用户还是不知道第一步做什么。
SPLIT_TEMPLATES: dict[str, list[str]] = {
    "knowledge": ["整理这个主题的知识地图", "做完一个最小练习", "写 200 字复述给自己看"],
    "health": ["安排三次 20 分钟运动", "把运动时间写进日程", "记录一周睡眠时长"],
    "efficiency": ["列出 3 个可交付物", "本周完成其中一个", "把另外两个排进下周"],
    "finance": ["算清这个目标要多少钱", "定一个每周储蓄额", "设一次月底提醒"],
    "mind": ["写下当前最大的一个困扰", "做一次 15 分钟复盘", "定一个可验证的小实验"],
}


def _days_since(when: datetime | date | None) -> int:
    """距今天数。None 当成「很久以前」，方便调用方统一比较。"""
    if when is None:
        return 10**6
    d = when.date() if isinstance(when, datetime) else when
    return max(0, (date.today() - d).days)


def _id_of(subject: str) -> int:
    try:
        return int(subject.split(":", 1)[1])
    except (IndexError, ValueError):
        return 0


# ---------------- 缺口识别 ----------------
def _gap_goal_no_task(db: Session) -> list[dict]:
    out: list[dict] = []
    goals = db.scalars(select(Goal).where(Goal.status == "active")).all()
    for g in goals:
        has = db.scalar(select(func.count(Task.id)).where(Task.goal_id == g.id)) or 0
        if has:
            continue
        age = _days_since(g.created_at)
        out.append(
            {
                "kind": "goal_no_task",
                "subject": f"goal:{g.id}",
                # 刚建的目标当天就问是打扰，放 3 天
                "severity": 2 if age >= 3 else 1,
                "title": g.title,
                "question": f"「{g.title}」还没有任何具体动作，要不要现在拆开？",
                "why": f"目标创建 {age} 天，任务数 0。目标不落到任务上，就只是一句愿望。",
                "agent_code": "planner",
                "choices": [
                    {"key": "split", "label": "拆成 3 个任务", "hint": "按领域模板生成，带截止日"},
                    {"key": "later", "label": "先放着", "hint": "7 天后再问"},
                    {"key": "archive", "label": "归档目标", "hint": "承认暂时不做了"},
                ],
            }
        )
    return out


def _gap_habit_broken(db: Session) -> list[dict]:
    out: list[dict] = []
    for h in db.scalars(select(Habit)).all():
        gap_days = _days_since(h.last_checkin) if h.last_checkin else _days_since(h.created_at)
        # 刚建的习惯不该被问责
        if gap_days < 3:
            continue
        out.append(
            {
                "kind": "habit_broken",
                "subject": f"habit:{h.id}",
                "severity": 3 if gap_days >= 7 else 2,
                "title": h.name,
                "question": f"「{h.name}」已经 {gap_days} 天没打卡了，要不要调一下频率？",
                "why": (
                    f"原设定每周 {h.target_per_week} 次，历史最长连续 {h.best_streak} 天，"
                    f"现在连续 {h.streak} 天。"
                ),
                "agent_code": "guardian",
                "choices": [
                    {"key": "reduce", "label": "降到每周 3 次", "hint": "先保住连续性，别追求满勤"},
                    {"key": "keep", "label": "保持原频率", "hint": "只是这周特殊，7 天后再看"},
                    {"key": "drop", "label": "删掉这个习惯", "hint": "历史打卡一并清除"},
                ],
            }
        )
    return out


def _gap_task_overdue(db: Session) -> list[dict]:
    today = date.today()
    rows = db.scalars(
        select(Task)
        .where(Task.status != "done", Task.due_date.is_not(None), Task.due_date < today)
        .order_by(Task.due_date)
    ).all()
    if len(rows) < 3:
        return []
    worst = _days_since(rows[0].due_date)
    return [
        {
            "kind": "task_overdue",
            "subject": "tasks",
            "severity": 3,
            "title": f"{len(rows)} 个任务逾期",
            "question": f"有 {len(rows)} 个任务逾期，最久的 {worst} 天。先怎么处理？",
            "why": "逾期任务会一直压在列表最上面，每看一眼都在消耗注意力，比删掉更贵。",
            "agent_code": "planner",
            "choices": [
                {"key": "postpone", "label": "全部顺延到今天", "hint": "重新承诺一次"},
                {"key": "postpone_p1", "label": "只顺延高优先级", "hint": "其余先挂着"},
                {"key": "drop_oldest", "label": "删掉逾期最久的 3 个", "hint": "承认它们不会做了"},
            ],
        }
    ]


def _gap_no_journal(db: Session) -> list[dict]:
    last = db.scalar(select(func.max(Journal.created_at)))
    gap_days = _days_since(last) if last else 30
    if gap_days < 7:
        return []
    return [
        {
            "kind": "no_journal",
            "subject": "journal",
            "severity": 1,
            "title": "记录断了",
            "question": f"最近 {min(gap_days, 30)} 天没有记录，这两天状态怎么样？",
            "why": "日志是复盘唯一的原始素材。没有它，洞察只能靠猜。",
            "agent_code": "reviewer",
            "choices": [
                {"key": "tired", "label": "有点累", "hint": "情绪 2/5，精力 2/5"},
                {"key": "ok", "label": "还行", "hint": "情绪 3/5，精力 3/5"},
                {"key": "good", "label": "状态不错", "hint": "情绪 4/5，精力 4/5"},
            ],
        }
    ]


def _gap_domain_idle(db: Session) -> list[dict]:
    """某个领域 30 天完全没有动作。

    三个信号都查：完成过任务 / 打过卡 / 写过带该领域标签的日志。
    只查任务会误判——健康领域可能全靠打卡在推进。
    """
    since = datetime.combine(date.today() - timedelta(days=QUIET_DAYS), datetime.min.time())
    active: set[str] = set()
    for d in db.scalars(
        select(Task.domain).where(Task.completed_at.is_not(None), Task.completed_at >= since)
    ):
        active.add(d)
    habit_domains = {h.id: h.domain for h in db.scalars(select(Habit)).all()}
    for hid, d in habit_domains.items():
        hit = db.scalar(
            select(func.count(HabitLog.id)).where(
                HabitLog.habit_id == hid,
                HabitLog.checkin_date >= since.date(),
            )
        )
        if hit:
            active.add(d)
    if db.scalar(select(func.count(Journal.id)).where(Journal.created_at >= since)):
        # 日志不分领域，视为心智维度有动作
        active.add("mind")

    out: list[dict] = []
    for d in DOMAINS:
        if d in active:
            continue
        label = DOMAIN_LABELS.get(d, d)
        out.append(
            {
                "kind": "domain_idle",
                "subject": f"domain:{d}",
                "severity": 1,
                "title": f"{label}方向停摆",
                "question": f"「{label}」已经 {QUIET_DAYS} 天没有任何动作了，还要继续吗？",
                "why": "五维雷达里这一维只有基线分。要么补一个动作，要么干脆放掉，别悬着。",
                "agent_code": "reviewer",
                "choices": [
                    {"key": "min_task", "label": "建一个 15 分钟的最小任务", "hint": "小到不可能失败"},
                    {"key": "mute", "label": "这个方向先放一放", "hint": "30 天内不再提"},
                ],
            }
        )
    return out


def _gap_mood_low(db: Session) -> list[dict]:
    recent = db.scalars(select(Journal).order_by(Journal.id.desc()).limit(3)).all()
    if len(recent) < 3:
        return []
    avg = sum(j.mood for j in recent) / len(recent)
    if avg > MOOD_LOW:
        return []
    return [
        {
            "kind": "mood_low",
            "subject": "mood",
            "severity": 3,
            "title": "情绪连续偏低",
            "question": f"最近 3 条日志情绪均值 {avg:.1f}/5，要不要先减一点负载？",
            "why": "情绪低的时候加任务只会进一步崩。先降负载，再谈效率。",
            "agent_code": "guardian",
            "choices": [
                {"key": "lighten", "label": "把今天非高优先级任务挪到明天", "hint": "只保留必须做的"},
                {"key": "journal", "label": "记一条状态日志", "hint": "写下来比闷着好"},
                {"key": "ignore", "label": "只是这两天", "hint": "3 天后再看"},
            ],
        }
    ]


def _gap_goal_risk(db: Session) -> list[dict]:
    """按当前进度线性外推，到期明显完不成的目标。"""
    out: list[dict] = []
    today = date.today()
    for g in db.scalars(
        select(Goal).where(Goal.status == "active", Goal.target_date.is_not(None))
    ).all():
        if g.target_date is None:
            continue
        total_days = max(1, (g.target_date - g.created_at.date()).days)
        elapsed = (today - g.created_at.date()).days
        left = (g.target_date - today).days
        if left < 0 or left > 45:
            continue
        expected = min(100.0, elapsed / total_days * 100)
        # 落后 20 个百分点以上才算「明显」，否则只是正常波动
        if g.progress >= expected - 20:
            continue
        pace = g.progress / max(elapsed, 1)
        projected = min(100, int(pace * total_days))
        out.append(
            {
                "kind": "goal_risk",
                "subject": f"goal_risk:{g.id}",
                "severity": 2,
                "title": g.title,
                "question": (
                    f"「{g.title}」还剩 {left} 天，进度 {g.progress}%。"
                    f"按这个速率到期只能到 {projected}%，要调整吗？"
                ),
                "why": f"已过 {elapsed}/{total_days} 天，实际进度比时间进度落后 {expected - g.progress:.0f} 个点。",
                "agent_code": "planner",
                "choices": [
                    {"key": "extend", "label": "延后 2 周", "hint": "给一个更现实的截止日"},
                    {"key": "open_ended", "label": "去掉截止日", "hint": "改成按进度推进"},
                    {"key": "keep", "label": "保持不变", "hint": "14 天后再评估"},
                ],
            }
        )
    return out


def _gap_memory_empty(db: Session) -> list[dict]:
    n = db.scalar(select(func.count(Memory.id)).where(Memory.status == "active")) or 0
    if n:
        return []
    return [
        {
            "kind": "memory_empty",
            "subject": "memory",
            "severity": 1,
            "title": "还不了解你",
            "question": "我的记忆库还是空的。先告诉我一件关于你的事？",
            "why": "没有长期记忆，每次对话都是陌生人第一次见面，建议只能给通用的。",
            "agent_code": "reviewer",
            "choices": [
                {"key": "early", "label": "我是早起型", "hint": "早上效率最高"},
                {"key": "night", "label": "我是夜猫子", "hint": "晚上效率最高"},
                {"key": "job", "label": "我在准备面试", "hint": "需要突击复习"},
            ],
        }
    ]


DETECTORS = (
    _gap_goal_no_task,
    _gap_habit_broken,
    _gap_task_overdue,
    _gap_no_journal,
    _gap_domain_idle,
    _gap_mood_low,
    _gap_goal_risk,
    _gap_memory_empty,
)


def find_gaps(db: Session) -> list[dict]:
    """扫一遍数据，返回当前所有缺口（不落库）。"""
    out: list[dict] = []
    for fn in DETECTORS:
        try:
            out.extend(fn(db))
        except Exception:
            # 单个探测器出错不该让整个访谈页空掉——这是「锦上添花」型功能，
            # 宁可少问一个问题，也不能因为某个字段为空就整页 500
            continue
    out.sort(key=lambda g: (-g["severity"], g["kind"]))
    return out


# ---------------- 生成与作废 ----------------
def _subject_born(db: Session, subject: str) -> datetime | None:
    """`goal:12` 里的 12 是哪一刻创建的；实体不存在返回 None。

    需要这个是因为 `subject` 是字符串、没有外键，实体删了记录还留着。更麻烦的是
    id 会被回收：InnoDB 的自增起点在服务重启时按 `max(id)+1` 重算，所以「删掉最高
    的几条 + 重启」之后新建的目标可能拿到同一个 id。于是「新建的目标怎么不问我
    要不要拆」的真实原因，是撞了一条上一轮遗留的 `dismissed + snooze_until` 记录。

    只看实体在不在不够——新实体也叫 `goal:151`，得比时间：静默记录比实体还老，
    说明它针对的是上一个化身。
    """
    kind, _, raw = (subject or "").partition(":")
    if not raw.isdigit():
        return datetime.min  # 解析不出来的别自作聪明，交给调用方按「存在」处理
    model = {"goal": Goal, "habit": Habit, "task": Task}.get(kind)
    if model is None:
        return datetime.min
    return db.scalar(select(model.created_at).where(model.id == int(raw)))


def _collapse_dupes(db: Session) -> int:
    """同一 `(kind, subject)` 有多条 pending 时，只留最早那条，其余作废。

    正常路径下不该出现（`refresh` 会先查后插，且加了进程内锁），但锁管不到
    多 worker / 多进程，而「同一个问题问两遍」比少问一句伤得多：用户会以为
    系统在重复犯错。留最早那条而不是最新，是为了不让列表顺序跳动。
    """
    rows = db.scalars(
        select(InterviewGap)
        .where(InterviewGap.status == "pending")
        .order_by(InterviewGap.id)
    ).all()
    seen: set[tuple[str, str]] = set()
    killed = 0
    for row in rows:
        key = (row.kind, row.subject)
        if key in seen:
            row.status = "expired"
            killed += 1
        else:
            seen.add(key)
    return killed


def refresh(db: Session) -> dict:
    """把当前缺口同步进表：新增、刷新措辞、作废已消失的。"""
    # 整个「查重 + 插入」必须串行。不加锁时，两个并发请求都会查到「还没有
    # pending」然后各插一条，前端刷新一下就看见同一个问题问了两遍。
    with _REFRESH_LOCK:
        found = find_gaps(db)
        now = datetime.now()
        created = refreshed = expired = 0

        for g in found:
            exists = db.scalar(
                select(InterviewGap).where(
                    InterviewGap.kind == g["kind"],
                    InterviewGap.subject == g["subject"],
                    InterviewGap.status == "pending",
                )
            )
            if exists:
                # 缺口还在，但措辞和严重度可能变了（比如又多断签一天）
                exists.severity = g["severity"]
                exists.question = g["question"]
                exists.why = g["why"]
                exists.choices = g["choices"]
                refreshed += 1
                continue

            # 用户点过「先放着」的，在 snooze_until 之前不重新生成。
            # 这里必须查 snooze_until 而不是「有没有 dismissed 记录」，
            # 否则一次「先放着」等于永久屏蔽。
            #
            # 但静默只对**同一个实体**有效。实体已经删了、或者静默记录比实体还老
            # （id 被回收后的上一个化身），都不该压着新问题。
            snoozed = db.scalar(
                select(InterviewGap).where(
                    InterviewGap.kind == g["kind"],
                    InterviewGap.subject == g["subject"],
                    InterviewGap.status == "dismissed",
                    InterviewGap.snooze_until.is_not(None),
                    InterviewGap.snooze_until > now,
                )
            )
            if snoozed:
                born = _subject_born(db, g["subject"])
                if born is not None and snoozed.created_at >= born:
                    continue

            db.add(InterviewGap(**g))
            created += 1

        live = {(g["kind"], g["subject"]) for g in found}
        for row in db.scalars(select(InterviewGap).where(InterviewGap.status == "pending")).all():
            if (row.kind, row.subject) not in live:
                # 用户自己把缺口补上了，问题必须跟着消失
                row.status = "expired"
                expired += 1

        # 新插入的行要 flush 出来才进得了这一次去重，否则本轮的重复插不进去统计
        db.flush()
        expired += _collapse_dupes(db)
        db.commit()
    return {"created": created, "refreshed": refreshed, "expired": expired, "total": len(found)}


def pending(db: Session) -> list[InterviewGap]:
    return list(
        db.scalars(
            select(InterviewGap)
            .where(InterviewGap.status == "pending")
            .order_by(InterviewGap.severity.desc(), InterviewGap.id.desc())
        ).all()
    )


def history(db: Session, limit: int = 20) -> list[InterviewGap]:
    return list(
        db.scalars(
            select(InterviewGap)
            .where(InterviewGap.status.in_(("answered", "dismissed")))
            .order_by(InterviewGap.id.desc())
            .limit(limit)
        ).all()
    )


# ---------------- 回答 ----------------
def answer(db: Session, gap_id: int, key: str) -> tuple[InterviewGap | None, str]:
    """执行选项绑定的动作。返回 (缺口, 结果说明)。"""
    gap = db.get(InterviewGap, gap_id)
    if gap is None:
        return None, "问题不存在"
    if gap.status != "pending":
        # 双击、或者两个标签页同时点，第二次必须无害
        return None, "这个问题已经处理过了"
    allowed = {c.get("key") for c in (gap.choices or [])}
    if key not in allowed:
        return None, "没有这个选项"

    msg, snooze_days = _apply(db, gap, key)
    if snooze_days:
        gap.status = "dismissed"
        gap.snooze_until = datetime.now() + timedelta(days=snooze_days)
    else:
        gap.status = "answered"
        gap.answered_at = datetime.now()
    gap.answer_key = key
    gap.result = msg[:255]
    db.commit()
    db.refresh(gap)
    return gap, msg


def dismiss(db: Session, gap_id: int, days: int = SNOOZE_DAYS) -> tuple[InterviewGap | None, str]:
    gap = db.get(InterviewGap, gap_id)
    if gap is None:
        return None, "问题不存在"
    if gap.status != "pending":
        return None, "这个问题已经处理过了"
    gap.status = "dismissed"
    gap.answer_key = "dismiss"
    gap.snooze_until = datetime.now() + timedelta(days=max(1, days))
    gap.result = f"{max(1, days)} 天内不再提"
    db.commit()
    db.refresh(gap)
    return gap, gap.result


def _snooze(days: int, msg: str) -> tuple[str, int]:
    return msg, days


def _apply(db: Session, gap: InterviewGap, key: str) -> tuple[str, int]:
    """kind × key → 真实动作。返回 (说明文案, 静默天数)，静默 0 表示这件事答完了。"""
    kind = gap.kind
    sid = _id_of(gap.subject)

    if kind == "goal_no_task":
        goal = db.get(Goal, sid)
        if goal is None:
            return "目标已经不存在了", 0
        if key == "split":
            return _split_goal(db, goal)
        if key == "later":
            return _snooze(SNOOZE_DAYS, f"{SNOOZE_DAYS} 天后再问这个目标")
        if key == "archive":
            goal.status = "archived"
            return f"「{goal.title}」已归档", 0

    if kind == "habit_broken":
        habit = db.get(Habit, sid)
        if habit is None:
            return "习惯已经不存在了", 0
        if key == "reduce":
            habit.target_per_week = 3
            habit.frequency = "weekly"
            return f"「{habit.name}」改为每周 3 次，先保住连续性", 0
        if key == "keep":
            return _snooze(SNOOZE_DAYS, "保持原频率，7 天后再看")
        if key == "drop":
            name = habit.name
            db.delete(habit)
            return f"「{name}」已删除，历史打卡一并清除", 0

    if kind == "task_overdue":
        today = date.today()
        overdue = db.scalars(
            select(Task)
            .where(Task.status != "done", Task.due_date.is_not(None), Task.due_date < today)
            .order_by(Task.due_date)
        ).all()
        if not overdue:
            return "逾期任务已经清空了", 0
        if key == "postpone":
            for t in overdue:
                t.due_date = today
            return f"{len(overdue)} 个逾期任务顺延到今天", 0
        if key == "postpone_p1":
            hit = [t for t in overdue if t.priority == 1] or list(overdue[:3])
            for t in hit:
                t.due_date = today
            return f"{len(hit)} 个高优先级任务顺延到今天", 0
        if key == "drop_oldest":
            hit = list(overdue[:3])
            for t in hit:
                db.delete(t)
            return f"删掉了逾期最久的 {len(hit)} 个任务", 0

    if kind == "no_journal":
        moods = {
            "tired": (2, 2, "有点累，先记一笔"),
            "ok": (3, 3, "还行，正常推进"),
            "good": (4, 4, "状态不错，可以多做一点"),
        }
        if key in moods:
            mood, energy, text = moods[key]
            db.add(Journal(title="快速记录", content=text, mood=mood, energy=energy))
            return f"已记下：{text}（情绪 {mood}/5，精力 {energy}/5）", 0

    if kind == "domain_idle":
        domain = gap.subject.split(":", 1)[1] if ":" in gap.subject else "efficiency"
        if key == "min_task":
            label = DOMAIN_LABELS.get(domain, domain)
            db.add(
                Task(
                    title=f"{label}：15 分钟最小动作",
                    domain=domain if domain in DOMAINS else "efficiency",
                    priority=2,
                    xp_reward=15,
                    due_date=date.today(),
                )
            )
            return f"已建一个 15 分钟的「{label}」最小任务", 0
        if key == "mute":
            return _snooze(30, "这个方向 30 天内不再提")

    if kind == "mood_low":
        if key == "lighten":
            today = date.today()
            hit = db.scalars(
                select(Task).where(
                    Task.status != "done",
                    Task.due_date == today,
                    Task.priority > 1,
                )
            ).all()
            for t in hit:
                t.due_date = today + timedelta(days=1)
            return f"把 {len(hit)} 个非高优先级任务挪到了明天", 0
        if key == "journal":
            db.add(Journal(title="状态记录", content="情绪偏低，先记下来看看原因", mood=2, energy=2))
            return "已记一条状态日志，复盘官会读到", 0
        if key == "ignore":
            return _snooze(3, "3 天后再看情绪")

    if kind == "goal_risk":
        goal = db.get(Goal, sid)
        if goal is None:
            return "目标已经不存在了", 0
        if key == "extend":
            base = goal.target_date or date.today()
            goal.target_date = base + timedelta(days=14)
            return f"截止日延到 {goal.target_date.isoformat()}", 0
        if key == "open_ended":
            goal.target_date = None
            return "去掉了截止日，改为按进度推进", 0
        if key == "keep":
            return _snooze(14, "保持不变，14 天后再评估")

    if kind == "memory_empty":
        facts = {
            "early": "作息：早起型，早上效率最高",
            "night": "作息：夜猫子，晚上效率最高",
            "job": "当前在准备面试，需要突击复习",
        }
        if key in facts:
            content = facts[key]
            # 走 mem.remember 而不是直接 db.add：它带槽位识别和同内容合并，
            # 同一个问题答两遍不该堆两条记忆
            mem.remember(db, "reviewer", content, scope=mem.GLOBAL, importance=0.8)
            return f"记住了：{content}", 0

    return "这个选项暂时没有可执行的动作", 0


def _split_goal(db: Session, goal: Goal) -> tuple[str, int]:
    titles = SPLIT_TEMPLATES.get(goal.domain, SPLIT_TEMPLATES["efficiency"])
    today = date.today()
    made = 0
    for i, title in enumerate(titles):
        dup = db.scalar(
            select(func.count(Task.id)).where(Task.goal_id == goal.id, Task.title == title)
        )
        if dup:
            continue
        db.add(
            Task(
                goal_id=goal.id,
                title=title[:160],
                domain=goal.domain,
                priority=2,
                status="todo",
                xp_reward=20,
                # 错开截止日，否则三个任务同一天到期，等于又造一堆逾期
                due_date=today + timedelta(days=3 + i * 4),
            )
        )
        made += 1
    if not made:
        return "这几个任务已经存在了，没有重复创建", 0
    db.flush()
    sync_goal_progress(db, goal.id)
    return f"已拆成 {made} 个任务，目标进度按完成率自动同步", 0


# ---------------- 统计 ----------------
def stats(db: Session) -> dict:
    rows = db.scalars(select(InterviewGap)).all()
    by_status: dict[str, int] = {}
    by_kind: dict[str, int] = {}
    for r in rows:
        by_status[r.status] = by_status.get(r.status, 0) + 1
        by_kind[r.kind] = by_kind.get(r.kind, 0) + 1
    answered = by_status.get("answered", 0)
    dismissed = by_status.get("dismissed", 0)
    # 回答率只看「答了 vs 放着」，expired 是缺口自己消失了，不该算用户没理
    touched = answered + dismissed
    return {
        "total": len(rows),
        "pending": by_status.get("pending", 0),
        "answered": answered,
        "dismissed": dismissed,
        "expired": by_status.get("expired", 0),
        "answer_rate": round(answered / touched, 4) if touched else 0.0,
        "by_kind": by_kind,
        "detectors": len(DETECTORS),
    }
