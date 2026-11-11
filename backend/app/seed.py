"""初始化数据：首次启动自动灌入一套真实感数据，保证 Demo 打开即有内容。"""
from __future__ import annotations

import random
from datetime import date, datetime, time, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .agents.registry import AGENT_SPECS
from .agents.stats import compute_streak, level_info
from .models import Agent, Event, Goal, Habit, HabitLog, Insight, Journal, Memory, Task, User

RNG = random.Random(20261103)


def _dt(days_ago: int, hour: int = 21, minute: int = 0) -> datetime:
    d = date.today() - timedelta(days=days_ago)
    return datetime.combine(d, time(hour=hour, minute=minute))


HABIT_SEEDS = [
    ("早起 6:30", "health", "🌅", 7, 0.86),
    ("运动 30 分钟", "health", "🏃", 5, 0.62),
    ("阅读 30 分钟", "knowledge", "📖", 7, 0.78),
    ("冥想 10 分钟", "mind", "🧘", 7, 0.55),
    ("记账", "finance", "💳", 7, 0.72),
]

GOAL_SEEDS = [
    ("30 天掌握 FastAPI 全栈开发", "knowledge", "从零搭出一个可上线的多 Agent 平台，产出可演示的 MVP。", 62, 24),
    ("体重降到 70kg 并稳定维持", "health", "每周运动 4 次以上，控制晚餐碳水，睡眠不低于 7 小时。", 45, 60),
    ("建立个人知识管理系统", "knowledge", "所有输入都能被检索、被复用，每月产出 2 篇沉淀。", 30, 90),
    ("把月储蓄率提升到 30%", "finance", "先付给自己，固定支出外只留一个弹性额度。", 25, 120),
]

TASK_SEEDS = [
    ("完成 FastAPI 接口联调", "efficiency", 1, "todo", 40, 0, 0),
    ("给多 Agent 编排加事件总线", "efficiency", 1, "todo", 35, 0, 1),
    ("写复盘官周报生成逻辑", "efficiency", 2, "todo", 25, 2, 2),
    ("读《深度工作》第三章", "knowledge", 2, "todo", 20, 2, 3),
    ("整理本周消费账单", "finance", 3, "todo", 15, 3, 4),
    ("跑步 5 公里", "health", 2, "todo", 20, 0, 5),
    ("设计五维雷达图配色", "efficiency", 4, "todo", 10, 5, 6),
    ("完成数据库表结构设计", "efficiency", 1, "done", 30, 1, 0),
    ("跑通 PyMySQL 连接池", "efficiency", 2, "done", 20, 2, 2),
    ("完成前端路由骨架", "efficiency", 2, "done", 25, 3, 3),
    ("阅读《认知觉醒》第一章", "knowledge", 2, "done", 20, 4, 4),
    ("完成本周 3 次运动", "health", 2, "done", 30, 5, 5),
    ("整理上季度储蓄数据", "finance", 3, "done", 15, 6, 6),
]

JOURNAL_SEEDS = [
    (
        3,
        "今天状态在线",
        (
            "上午把 FastAPI 的接口骨架搭完了，跑通第一个 200 的时候有点小兴奋。"
            "下午效率掉了，刷了半小时手机。晚上跑步 5 公里，回来整个人是清爽的。"
        ),
        4,
        4,
        "开发,运动",
    ),
    (
        2,
        "有点内耗",
        "计划做三件事，结果只推进了一件。一直在纠结架构要不要重构，想着想着就焦虑了，最后什么都没做。可能是我把事情想得太大块了。",
        2,
        2,
        "焦虑,复盘",
    ),
    (
        1,
        "平静的一天",
        "按部就班地写代码、读书、记账。没有特别开心也没有特别难受。晚上十点半就睡了，感觉睡眠质量在变好。",
        3,
        3,
        "日常",
    ),
]


def ensure_agents(db: Session) -> int:
    """补齐 Agent 花名册。

    这不是演示数据，是**系统必需数据**：所有 Agent 接口都按 code 查这张表，
    缺了就直接 404「Agent 不存在: planner」。所以它和 SEED_DEMO_DATA 无关，
    任何环境都要执行。

    按 code 判重，可重复调用；将来加了新 Agent 也会在这里自动补上。
    """
    existing = set(db.scalars(select(Agent.code)).all())
    added = 0
    for spec in AGENT_SPECS:
        if spec["code"] in existing:
            continue
        db.add(
            Agent(
                code=spec["code"],
                name=spec["name"],
                role=spec["role"],
                emoji=spec["emoji"],
                color=spec["color"],
                domain=spec["domain"],
                description=spec["description"],
                system_prompt=spec["system_prompt"],
                enabled=True,
                total_runs=0,
            )
        )
        added += 1
    if added:
        db.commit()
    return added


def seed_if_empty(db: Session) -> bool:
    # 判据用 User 表而不是 Agent 表：Agent 现在由 ensure_agents 独立负责，
    # 继续拿它当判据的话，先补花名册就会让演示数据被永久跳过——
    # 而且不报错，只是「新库打开是空的」。
    if (db.scalar(select(func.count(User.id))) or 0) > 0:
        return False

    # 1. 用户
    user = User(
        id=1,
        name="探索者",
        motto="把生活当成一个可迭代的系统",
        avatar="🧑‍🚀",
        xp=0,
        level=1,
    )
    db.add(user)
    db.commit()

    # 2. 目标
    goals: list[Goal] = []
    for title, domain, desc, progress, days in GOAL_SEEDS:
        g = Goal(
            title=title,
            domain=domain,
            description=desc,
            progress=progress,
            status="active",
            target_date=date.today() + timedelta(days=days),
            created_at=_dt(days + 10, 9),
        )
        db.add(g)
        goals.append(g)
    db.commit()

    # 4. 任务
    goal_pool = {g.domain: g for g in goals}
    xp_total = 0
    for title, domain, priority, status, xp, due_offset, days_ago in TASK_SEEDS:
        goal = goal_pool.get(domain)
        goal_id = goal.id if goal else (goals[0].id if domain == "efficiency" else None)
        t = Task(
            goal_id=goal_id,
            title=title,
            domain=domain,
            priority=priority,
            status=status,
            xp_reward=xp,
            due_date=date.today() + timedelta(days=due_offset),
            created_at=_dt(days_ago + 1, 10),
            completed_at=_dt(days_ago, 18) if status == "done" else None,
        )
        if status == "done":
            xp_total += xp
        db.add(t)
    db.commit()

    # 5. 习惯 + 21 天打卡历史
    for name, domain, icon, target, prob in HABIT_SEEDS:
        h = Habit(
            name=name,
            domain=domain,
            icon=icon,
            frequency="daily",
            target_per_week=target,
            created_at=_dt(30, 8),
        )
        db.add(h)
        db.commit()

        days: list[date] = []
        for i in range(21, -1, -1):
            d = date.today() - timedelta(days=i)
            hit = RNG.random() < prob
            if hit:
                days.append(d)
                db.add(HabitLog(habit_id=h.id, checkin_date=d, note=""))
        db.commit()

        h.total_checkins = len(days)
        if days:
            h.last_checkin = max(days)
            # streak：从今天或昨天往回数
            cursor = date.today() if date.today() in days else date.today() - timedelta(days=1)
            streak = 0
            day_set = set(days)
            while cursor in day_set:
                streak += 1
                cursor -= timedelta(days=1)
            h.streak = streak
            best, run = 0, 0
            for i in range(21, -1, -1):
                d = date.today() - timedelta(days=i)
                run = run + 1 if d in day_set else 0
                best = max(best, run)
            h.best_streak = max(best, streak)
            xp_total += len(days) * 10
        db.commit()

    # 6. 日志
    for days_ago, title, content, mood, energy, tags in JOURNAL_SEEDS:
        db.add(
            Journal(
                title=title,
                content=content,
                mood=mood,
                energy=energy,
                tags=tags,
                ai_reply="",
                created_at=_dt(days_ago, 22),
            )
        )
    db.commit()

    # 7. 用户 XP
    user = db.get(User, 1)
    user.xp = xp_total
    user.level = level_info(xp_total)["level"]
    db.commit()

    # 8. 历史事件流
    event_seeds = [
        (6, "task.completed", "完成数据库表结构设计", "system"),
        (5, "goal.created", "新目标上线：30 天掌握 FastAPI 全栈开发", "user"),
        (4, "habit.checkin", "习惯打卡：阅读 30 分钟（连续 6 天）", "guardian"),
        (3, "journal.created", "写下今日日志（情绪 4/5）", "user"),
        (2, "habit.missed", "习惯断签预警：运动 30 分钟", "guardian"),
        (1, "agent.run", "阿序（日程规划师）完成一次推理", "planner"),
    ]
    for days_ago, etype, title, source in event_seeds:
        db.add(
            Event(
                type=etype,
                source=source,
                title=title,
                payload={"seed": True},
                created_at=_dt(days_ago, 20),
            )
        )
    db.commit()

    # 9. 一条预置复盘洞察
    streak = compute_streak(db)
    db.add(
        Insight(
            agent_code="reviewer",
            title=f"本周复盘报告 · 连续 {streak} 天",
            content=(
                "## 🔍 本周复盘\n\n"
                "**数据快照**：完成任务 6 个 · 习惯达成率 71% · 情绪均值 3.0/5\n\n"
                "### 三个关键发现\n"
                "1. **产出节奏**：任务完成集中在周初，周中存在明显断档，说明你依赖状态而非系统。\n"
                "2. **习惯短板**：`冥想 10 分钟` 完成率最低，是五维里最薄的一环。\n"
                "3. **状态曲线**：情绪均值 3.0/5，精力均值 3.0/5，处于「能运转但不兴奋」的区间。\n\n"
                "### 真正的瓶颈\n"
                "> 不是时间不够，是习惯的启动摩擦太高——你在每天重新做一次「要不要做」的决定。\n\n"
                "### 下周一个可验证实验\n"
                "- **实验**：把 `冥想 10 分钟` 降到 3 分钟，连续 7 天不断签。\n"
                "- **验证标准**：7 天后 streak ≥ 5，且没有产生抵触情绪。\n"
            ),
            period="weekly",
            score=68,
            created_at=_dt(1, 22),
        )
    )

    # 10. 预置 Agent 记忆
    db.add(
        Memory(
            agent_code="reviewer",
            kind="insight",
            content="用户的任务完成集中在周初，周中存在明显断档，倾向于依赖状态而非系统。",
            importance=0.8,
            created_at=_dt(1, 22),
        )
    )
    db.add(
        Memory(
            agent_code="planner",
            kind="fact",
            content="用户偏好深度工作时段在上午 9:00–11:00，下午效率明显下降。",
            importance=0.7,
            created_at=_dt(2, 22),
        )
    )
    db.commit()
    return True
