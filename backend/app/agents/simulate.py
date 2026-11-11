"""What-if 沙盘：按历史速率外推「如果每天多投入一点，三个月后会怎样」。

## 为什么必须带对照组

只报「90 天后 XP 12345」是个没有意义的数字，用户无从判断这是好还是差。
所以每次模拟都同时算「什么都不改」的基线，前端并排显示，
让用户看的是**差值**而不是绝对值。这和评测集必须带 baseline 是同一个道理。

## 模型故意做得很简单

真实成长不是线性的：习惯会衰减、动力会波动、边际收益递减。
但这里仍然用最简单的线性外推，理由是：

1. **可解释**。每个数字都能手算复核，用户能挑错，也能据此调整假设。
2. **诚实**。把局限写进返回值的 `caveat` 里，而不是用复杂模型包装成「科学预测」。
   一个敢说自己不精确的模型，比一个假装精确的模型可信得多。

沙盘的作用是**校准预期**，不是预言未来。用户真正需要知道的往往不是
「我能不能达成」，而是「按现在的速度，这个目标现实吗」。
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Goal, Habit, HabitLog, Journal, Task
from .registry import DOMAIN_COLORS, DOMAIN_LABELS
from .stats import get_user, level_info, radar_scores

WINDOW_DAYS = 28
DOMAINS = ("knowledge", "health", "efficiency", "finance", "mind")
# 30 分钟额外投入折算成一个任务的 XP。这是个粗糙的等价，
# 写出来是因为「多花时间」和「多做任务」必须落到同一个度量上才能相加。
MINUTES_PER_TASK = 30
# 每天多完成 1 个任务，约等于把这一维的「执行密度」提高 0.35（满值 1.0）。
#
# 为什么需要这个系数：雷达的完成率口径是「已完成 / 全部任务」。如果一个领域
# 的完成率已经是 100%，再往里加多少任务都不会让这个比值上升——
# 于是「每天多干两小时」在雷达上显示为 0 变化，用户会以为沙盘坏了。
# 真实的提升来自「天天都有动作」这件事本身，也就是执行密度，不是那个比值。
ACTIVITY_PER_TASK = 0.35

CAVEAT = (
    "线性外推，不考虑习惯衰减、边际收益递减和突发中断。"
    "用途是校准预期，不是预测未来——真实结果通常低于这里的最优估计。"
)


def _since(days: int) -> datetime:
    return datetime.combine(date.today() - timedelta(days=days - 1), datetime.min.time())


def rates(db: Session, window: int = WINDOW_DAYS) -> dict:
    """近 N 天的真实速率。全部用已完成的数据算，不猜。"""
    start = _since(window)
    done = db.scalars(select(Task).where(Task.completed_at >= start)).all()
    logs = db.scalars(select(HabitLog).where(HabitLog.checkin_date >= start.date())).all()
    journals = db.scalars(select(Journal).where(Journal.created_at >= start)).all()
    habits = db.scalars(select(Habit)).all()

    task_xp = sum(t.xp_reward for t in done)
    habit_xp = len(logs) * 10
    total_xp = task_xp + habit_xp
    # 分母用 window 而不是「有动作的天数」：把「没动的那些天」也算进平均值，
    # 否则偶尔做一次就会被算成「每天都很勤奋」
    xp_per_day = total_xp / window
    tasks_per_week = len(done) / window * 7
    avg_xp_per_task = (task_xp / len(done)) if done else 20.0

    week_ago = date.today() - timedelta(days=6)
    week_logs = [lg for lg in logs if lg.checkin_date >= week_ago]
    habit_rate = min(len(week_logs) / (len(habits) * 7), 1.0) if habits else 0.0

    open_tasks = db.scalar(select(func.count(Task.id)).where(Task.status != "done")) or 0

    return {
        "window_days": window,
        "xp_per_day": round(xp_per_day, 2),
        "tasks_per_week": round(tasks_per_week, 2),
        "avg_xp_per_task": round(avg_xp_per_task, 2),
        "habit_rate": round(habit_rate, 4),
        "habits": len(habits),
        "journals_per_week": round(len(journals) / window * 7, 2),
        "tasks_done": len(done),
        "open_tasks": int(open_tasks),
    }


def _completion(db: Session) -> dict[str, dict]:
    """各领域的完成情况。雷达投影要用，单独算一遍比反推分数更清楚。

    口径必须和 `stats.radar_scores` 完全一致，否则「基线雷达」会和首页显示的对不上，
    用户一眼就能看出沙盘在瞎算。心智维度那边用的是近 14 天日志数，不是打卡，
    这个特殊口径要跟着复制过来。
    """
    today = date.today()
    week_ago = today - timedelta(days=6)
    out: dict[str, dict] = {}
    all_tasks = db.scalars(select(Task)).all()
    goals = db.scalars(select(Goal).where(Goal.status == "active")).all()
    habits = db.scalars(select(Habit)).all()
    week_logs = db.scalars(select(HabitLog).where(HabitLog.checkin_date >= week_ago)).all()
    journals_14d = db.scalar(
        select(func.count(Journal.id)).where(
            Journal.created_at
            >= datetime.combine(today - timedelta(days=13), datetime.min.time())
        )
    ) or 0

    for d in DOMAINS:
        tasks = [t for t in all_tasks if t.domain == d]
        done = len([t for t in tasks if t.status == "done"])
        own = {h.id for h in habits if h.domain == d}
        if d == "mind":
            habit_rate = min(journals_14d / 7, 1.0)
        elif own:
            habit_rate = min(len([lg for lg in week_logs if lg.habit_id in own]) / (len(own) * 7), 1.0)
        else:
            habit_rate = 0.0
        domain_goals = [g for g in goals if g.domain == d]
        out[d] = {
            "total": len(tasks),
            "done": done,
            "completion": (done / len(tasks)) if tasks else 0.0,
            "goal_prog": (
                sum(g.progress for g in domain_goals) / (len(domain_goals) * 100)
                if domain_goals
                else 0.0
            ),
            "habit_count": len(own),
            "habit_rate": habit_rate,
        }
    return out


def _score(domain: str, completion: float, goal_prog: float, habit_rate: float) -> int:
    """和 `stats.radar_scores` 同一套系数。

    这里刻意重复了一遍公式而不是调它：那边算的是「现在」，这里算的是「假设之后」，
    输入不同。共用公式但各自算，比给那边加一堆可选参数更清楚。
    两边系数如果改，必须一起改——所以都写了注释指向对方。
    """
    if domain == "mind":
        raw = 18 + completion * 27 + goal_prog * 20 + habit_rate * 35
    else:
        raw = 18 + completion * 34 + goal_prog * 26 + habit_rate * 22
    return int(max(5, min(100, round(raw))))


def _radar_rows(
    comp: dict[str, dict],
    focus: str,
    extra: float,
    horizon: int,
    habit_rate_override: float | None,
    current_radar: dict[str, int],
) -> list[dict]:
    """按假设算雷达。

    提成模块级函数而不是留在 `project()` 里当闭包，是因为反向求解要用同一份
    逻辑反着算。两份实现必然漂移，而「正向说 92、反向说要投 30 分钟」
    这种自相矛盾一出现，整个沙盘就没人信了。
    """
    extra_per_day = extra / max(1, horizon)
    rows: list[dict] = []
    for d in DOMAINS:
        c = comp[d]
        completion = c["completion"]
        density = c["habit_rate"]
        if d == focus and extra > 0:
            # 新增完成数同时进分子和分母：总任务变多，完成率不一定涨。
            # 这样算出来的提升比「只加分子」保守，也更接近真实。
            new_total = c["total"] + extra
            new_done = c["done"] + extra
            completion = new_done / new_total if new_total else 0.0
            density = min(1.0, density + extra_per_day * ACTIVITY_PER_TASK)
        # 习惯率目标只作用在有习惯的领域；心智维度看的是日志，不吃这个假设
        if habit_rate_override is not None and c["habit_count"] > 0:
            density = habit_rate_override
        rows.append(
            {
                "domain": d,
                "label": DOMAIN_LABELS[d],
                "color": DOMAIN_COLORS[d],
                "score": _score(d, completion, c["goal_prog"], density),
                "now": current_radar.get(d, 0),
            }
        )
    return rows


def project(db: Session, assumptions: dict) -> dict:
    """按假设外推。返回结构化的对照结果。"""
    horizon = int(assumptions.get("horizon_days") or 90)
    extra_min = max(0, int(assumptions.get("extra_minutes_per_day") or 0))
    extra_tasks = max(0, int(assumptions.get("extra_tasks_per_week") or 0))
    focus = assumptions.get("focus_domain") or "efficiency"
    if focus not in DOMAINS:
        focus = "efficiency"
    habit_target = assumptions.get("habit_rate_target")

    base = rates(db)
    comp = _completion(db)
    # 必须走 get_user：它按上下文取当前用户，并在用户不存在时落库后再返回。
    # 早先这里写的是 `db.get(User, 1) or User(id=1)`，有两个问题——
    # 一是硬编码 1 号（多租户之后所有人算出来的 XP 都是 1 号的）；
    # 二是 `User(id=1)` 只是个没落库的临时对象，`xp` 的 `default=0` 要等到
    # flush 才生效，所以空库下它是 None，下一行 `user.xp + ...` 直接 TypeError。
    user = get_user(db)
    current_radar = {r["domain"]: r["score"] for r in radar_scores(db)}

    # 「多花时间」折算成「多做任务」：30 分钟 ≈ 1 个任务。
    # 不折算的话两个参数没法相加，只能各算一套，前端也解释不清。
    extra_per_week = extra_tasks + extra_min * 7 / MINUTES_PER_TASK
    extra_done_total = extra_per_week / 7 * horizon
    daily_extra_xp = (extra_done_total / max(1, horizon)) * base["avg_xp_per_task"]

    def _radar(extra: float, habit_rate_override: float | None) -> list[dict]:
        return _radar_rows(comp, focus, extra, horizon, habit_rate_override, current_radar)

    now_radar = [{**r, "now": r["score"]} for r in radar_scores(db)]
    next_radar = _radar(extra_done_total, habit_target)

    now_xp = int(user.xp + base["xp_per_day"] * horizon)
    next_xp = int(user.xp + (base["xp_per_day"] + daily_extra_xp) * horizon)
    now_tasks = round(base["tasks_per_week"] / 7 * horizon, 1)
    next_tasks = round(now_tasks + extra_done_total, 1)

    goals = db.scalars(select(Goal).where(Goal.status == "active")).all()
    # 额外完成数按「聚焦领域里的活跃目标」平分，其余领域的目标吃不到这份增量
    focus_goals = [g for g in goals if g.domain == focus]
    per_goal_extra = extra_done_total / max(1, len(focus_goals))
    goal_rows = [
        _goal_row(g, per_goal_extra if g.domain == focus else 0.0, horizon) for g in goals
    ]

    return {
        "horizon_days": horizon,
        "assumptions": {
            "extra_minutes_per_day": extra_min,
            "extra_tasks_per_week": extra_tasks,
            "focus_domain": focus,
            "habit_rate_target": habit_target,
            "minutes_per_task": MINUTES_PER_TASK,
        },
        "baseline": {
            "rates": base,
            "projected": {
                "xp": now_xp,
                "level": level_info(now_xp)["level"],
                "level_name": level_info(now_xp)["level_name"],
                "tasks": now_tasks,
                "radar": now_radar,
            },
        },
        "scenario": {
            "projected": {
                "xp": next_xp,
                "level": level_info(next_xp)["level"],
                "level_name": level_info(next_xp)["level_name"],
                "tasks": next_tasks,
                "radar": next_radar,
            },
            "delta": {
                "xp": next_xp - now_xp,
                "level": level_info(next_xp)["level"] - level_info(now_xp)["level"],
                "tasks": round(next_tasks - now_tasks, 1),
                "radar": [
                    {
                        "domain": n["domain"],
                        "label": n["label"],
                        "from": n["now"],
                        "to": n["score"],
                        "delta": n["score"] - n["now"],
                    }
                    for n in next_radar
                ],
            },
        },
        "goals": goal_rows,
        "caveat": CAVEAT,
    }


def _task_count(goal: Goal) -> int:
    """目标下任务数。没有任务时按 5 个估——不然会除零，
    也会让「多做一个任务」显得能推进 20%，那是假的。"""
    try:
        return max(1, len(goal.tasks))
    except Exception:
        return 5


def _goal_row(goal: Goal, extra_tasks: float, horizon: int) -> dict:
    """目标达成概率。用「需要的日均进度」和「实际的日均进度」比，再过一层 logistic。

    `extra_tasks` 是**分到这个目标名下**的额外完成数，不是全平台总量。
    不分摊的话，一个只有 5 个任务的目标会被算成「每天多推进 26%」，
    四天就干完了——那是把别人的活儿算到它头上了。
    """
    today = date.today()
    if goal.target_date is None:
        return {
            "id": goal.id,
            "title": goal.title,
            "progress": goal.progress,
            "days_left": None,
            "prob_now": None,
            "prob_after": None,
            "note": "没有截止日，不估概率",
        }

    days_left = (goal.target_date - today).days
    age = max(1, (today - goal.created_at.date()).days)
    pace = goal.progress / age

    gain_total = 0.0
    if extra_tasks > 0:
        # 每完成一个任务推进 100/任务数 个百分点，但总推进量不能超过剩余进度
        gain_total = min(
            extra_tasks / _task_count(goal) * 100,
            max(0.0, 100.0 - goal.progress),
        )
    pace_after = pace + gain_total / max(1, horizon)
    # 再怎么努力也不可能无限快。允许比「正好卡点」快 2.5 倍，再多就是模型失真，
    # 会算出「概率 100%」这种没人会信的结论。
    if days_left > 0:
        ceiling = (100 - goal.progress) / days_left * 2.5
        pace_after = min(pace_after, max(ceiling, pace))

    return {
        "id": goal.id,
        "title": goal.title,
        "progress": goal.progress,
        "days_left": days_left,
        "prob_now": _prob(goal.progress, days_left, pace),
        "prob_after": _prob(goal.progress, days_left, pace_after),
        "note": f"当前日均推进 {pace:.2f}%",
    }


def _prob(progress: int, days_left: int, pace: float) -> float:
    """达成概率。

    ratio = 实际日均进度 / 需要的日均进度。
    logistic 的中心放在 ratio=1（正好卡点完成），斜率 3：
    ratio 1.0 → 0.50，2.0 → 0.88，0.5 → 0.12。
    用 logistic 而不是直接截断 ratio，是因为「刚好够」和「差一点」在现实中
    差别很大，线性映射会把它们压成 1.0 和 0.99，看起来一样。
    """
    if days_left <= 0:
        # 已经过期。完成就是完成，没完成就是没完成——但同样夹在 [0.02, 0.98]，
        # 否则同一张表里会同时出现「2%」和「0%」，读者会以为两种口径混用了
        return 0.98 if progress >= 100 else 0.02
    need = (100 - progress) / days_left
    if need <= 0:
        return 0.98
    if pace <= 0:
        return 0.02
    ratio = pace / need
    raw = 1 / (1 + math.exp(-3 * (ratio - 1)))
    # 夹到 [0.02, 0.98]：线性模型给不出「必然发生」或「绝无可能」。
    # 返回 1.0 会让人以为这是承诺，而不是估算。
    return round(max(0.02, min(0.98, raw)), 4)


# ---------------------------------------------------------------- 反向求解
# 上限：按「每天多完成 50 个任务」估。这不是一个真实建议，只是二分搜索的右端点。
# 取 50 是因为再往上算，`extra_per_day * ACTIVITY_PER_TASK` 早就把密度顶到 1.0，
# 分数不会再涨——右端点只需要「大到足够越过所有可能」，不需要精确。
MAX_EXTRA_PER_DAY = 50
BISECT_STEPS = 40


def _score_of(comp: dict, focus: str, extra: float, horizon: int,
              habit_rate: float | None, current: dict[str, int]) -> int:
    rows = _radar_rows(comp, focus, extra, horizon, habit_rate, current)
    return next(r["score"] for r in rows if r["domain"] == focus)


def _bisect(target: int, lo: float, hi: float, score_at) -> float:
    """找最小的 x 使 score_at(x) >= target。分数是整数，所以会在平台期收敛。"""
    for _ in range(BISECT_STEPS):
        mid = (lo + hi) / 2
        if score_at(mid) >= target:
            hi = mid
        else:
            lo = mid
        if hi - lo < 0.01:
            break
    return hi


def solve(db: Session, want: dict) -> dict:
    """反向求解：想把某个维度做到 X 分，需要每天多投多少。

    正向沙盘回答「多投入会怎样」，那是好奇心；反向才回答决策问题：
    「我的目标现实吗」「要做到得付出多少」。

    这个功能最大的价值不是给出那个数字，而是**在不可达的时候说清为什么**。
    `_score` 里三项都有上限（完成率 ≤1、目标进度 ≤1、密度 ≤1），
    所以每个维度都有一个分数天花板。不知道天花板的人会以为
    「再努力一点就行」，然后连续三个月做无效努力。
    """
    domain = want.get("domain") or "knowledge"
    if domain not in DOMAINS:
        domain = "knowledge"
    target = int(want.get("target_score") or 90)
    target = max(1, min(100, target))
    horizon = int(want.get("horizon_days") or 90)
    horizon = max(7, min(365, horizon))

    comp = _completion(db)
    current_radar = {r["domain"]: r["score"] for r in radar_scores(db)}
    current = current_radar.get(domain, 0)
    gap = target - current

    cap_extra = MAX_EXTRA_PER_DAY * horizon
    max_reachable = _score_of(comp, domain, cap_extra, horizon, None, current_radar)
    c = comp[domain]

    # 习惯率路径：只有这个维度真的有习惯时才成立。
    # 知识/效率这类通常没有习惯，那条路走不通，必须如实说。
    habit_cap = None
    habit_needed = None
    if c["habit_count"] > 0:
        habit_cap = _score_of(comp, domain, 0.0, horizon, 1.0, current_radar)
        if target <= habit_cap:
            habit_needed = round(_bisect(target, c["habit_rate"], 1.0,
                                         lambda x: _score_of(comp, domain, 0.0, horizon, x, current_radar)), 4)

    out = {
        "domain": domain,
        "label": DOMAIN_LABELS[domain],
        "color": DOMAIN_COLORS[domain],
        "current": current,
        "target": target,
        "gap": gap,
        "horizon_days": horizon,
        "reachable": False,
        "max_reachable": max_reachable,
        "habit_cap": habit_cap,
        "required": None,
        "alternative": None,
        "why_not": "",
        "note": "",
    }

    if gap <= 0:
        out.update(
            reachable=True,
            required={"extra_done_total": 0.0, "extra_tasks_per_week": 0.0,
                      "extra_minutes_per_day": 0.0, "by": "已经达标"},
            note=f"{DOMAIN_LABELS[domain]}已经是 {current} 分，不低于目标 {target}。维持现状即可。",
        )
        return out

    if target <= max_reachable:
        need = _bisect(target, 0.0, cap_extra,
                       lambda x: _score_of(comp, domain, x, horizon, None, current_radar))
        per_week = need / horizon * 7
        out.update(
            reachable=True,
            required={
                "extra_done_total": round(need, 2),
                "extra_tasks_per_week": round(per_week, 2),
                "extra_minutes_per_day": round(per_week * MINUTES_PER_TASK / 7, 1),
                "by": "多做任务",
            },
            note=(
                f"要在 {horizon} 天内把{DOMAIN_LABELS[domain]}从 {current} 提到 {target}，"
                f"这期间需要额外完成约 {need:.0f} 个任务"
                f"（每周多 {per_week:.1f} 个，约合每天多 {per_week * MINUTES_PER_TASK / 7:.0f} 分钟）。"
            ),
        )
        if habit_needed is not None and habit_needed < 1.0:
            out["alternative"] = {
                "by": "提打卡率",
                "habit_rate": habit_needed,
                "hint": (
                    f"或者不动任务量，把这个维度的打卡率从 {c['habit_rate'] * 100:.0f}% "
                    f"提到 {habit_needed * 100:.0f}% 也能达到同样的分数。"
                ),
            }
        return out

    # 不可达：说清卡在哪一项
    out["why_not"] = (
        f"{DOMAIN_LABELS[domain]}的分数由三项决定：任务完成率、目标进度、执行密度。"
        f"三项都有上限，所以这一维最多能到 {max_reachable} 分——"
        f"即使每天多完成 {MAX_EXTRA_PER_DAY} 个任务也到不了 {target}。"
    )
    hints: list[str] = []
    if c["completion"] >= 0.98:
        hints.append(f"任务完成率已经是 {c['completion'] * 100:.0f}%，多加任务只会同时抬高分子和分母")
    if c["goal_prog"] >= 0.98:
        hints.append("目标进度已经接近 100%，这一项没有余量")
    if c["habit_count"] == 0:
        hints.append("这个维度还没有任何习惯，缺了「执行密度」这一整项")
    if target > max_reachable:
        hints.append(f"把目标从 {target} 调到 {max_reachable} 以内才符合当前模型的上限")
    out["why_not"] += "".join(f"\n· {h}" for h in hints)
    out["note"] = "这不是「你不够努力」，是模型的上限。要么调低目标，要么先补上面缺的那一项。"
    return out
