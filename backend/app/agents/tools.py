"""Agent 工具层：把「建议」变成「动作」。

设计原则：
1. **只开放非破坏性工具** —— 没有删除类工具，最坏情况是多建了一条任务，用户自己删得掉。
2. **每次调用都留痕** —— 入参、结果、变更前后都写进 `agent_runs.actions`，可回溯。
3. **工具返回的是人话** —— `summary` 直接给用户看，`data` 给模型看（要小）。
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Conversation, Goal, Habit, HabitLog, Journal, Message, Plan, Task
from . import memory as mem
from .plan_store import expire_stale
from .registry import AGENT_MAP
from .stats import add_xp, sync_goal_progress, weekly_series

CHECKIN_XP = 10
JOURNAL_XP = 8
DEFAULT_TASK_XP = 30

DOMAIN_LABELS = {
    "knowledge": "学习",
    "health": "健康",
    "finance": "财务",
    "efficiency": "效率",
    "mind": "心智",
}

PRIORITY_LABELS = {1: "P1 最高", 2: "P2 高", 3: "P3 中", 4: "P4 低"}


@dataclass
class Tool:
    name: str
    label: str
    description: str
    params: dict[str, dict]
    handler: Callable[[Session, dict], dict]
    risk: str = "write"
    examples: list[str] = field(default_factory=list)

    def schema(self) -> dict:
        props: dict[str, Any] = {}
        required: list[str] = []
        for key, spec in self.params.items():
            item: dict[str, Any] = {"type": spec.get("type", "string"), "description": spec["desc"]}
            if "enum" in spec:
                item["enum"] = spec["enum"]
            if spec.get("type") == "array":
                item["items"] = spec.get("items", {"type": "string"})
            props[key] = item
            if spec.get("required"):
                required.append(key)
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": props,
                    "required": required,
                },
            },
        }


# ---------------------------------------------------------------- 工具函数
def _as_date(value: Any) -> date | None:
    if not value:
        return None
    if isinstance(value, date):
        return value
    text = str(value).strip().replace("/", "-")
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M", "%m-%d"):
        try:
            d = datetime.strptime(text, fmt).date()
            if fmt == "%m-%d":
                d = d.replace(year=date.today().year)
            return d
        except ValueError:
            continue
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _need_choice(kind: str, rows: list, reason: str) -> dict:
    """匹配到多个候选时不猜，把候选交回给用户点。

    以前这里只说「请说得更具体一些」——用户得重新组织一遍语言，
    而模型也可能在同一句话上再猜错一次。返回结构化选项后，
    前端可以渲染成可点的按钮，一次点击就定了。
    """
    options: list[dict] = []
    for row in rows[:6]:
        if kind == "task":
            sub = f"P{row.priority}"
            if row.due_date:
                sub += f" · 截止 {row.due_date.isoformat()}"
            if row.status == "done":
                sub += " · 已完成"
            options.append({"id": row.id, "label": row.title, "sub": sub})
        else:
            options.append(
                {
                    "id": row.id,
                    "label": row.name,
                    "sub": f"连续 {row.streak} 天 · 本周 {row.target_per_week} 次目标",
                }
            )
    return {
        "ok": False,
        "need_choice": True,
        "options": options,
        "summary": reason,
        "data": {"candidates": len(rows)},
    }


def _find_task(db: Session, args: dict) -> tuple[Task | None, str, list[Task]]:
    """按 id 或标题定位任务。返回 (任务, 错误, 候选列表)。

    第三个返回值是「需要用户选一个」的候选；有候选时前两个为 None / ""。
    """
    task_id = args.get("task_id")
    if task_id:
        task = db.get(Task, int(task_id))
        return (task, "", []) if task else (None, f"任务 #{task_id} 不存在", [])

    title = (args.get("title") or "").strip()
    if not title:
        return None, "需要提供 task_id 或 title", []

    exact = db.scalar(select(Task).where(Task.title == title))
    if exact:
        return exact, "", []

    rows = db.scalars(select(Task).where(Task.title.like(f"%{title}%"))).all()
    if len(rows) == 1:
        return rows[0], "", []
    if not rows:
        return None, f"没找到标题包含「{title}」的任务", []
    return None, f"匹配到 {len(rows)} 个任务，选一个：", list(rows)


def _sync_goal(db: Session, goal_id: int | None) -> None:
    """保留薄封装，实际逻辑在 stats.sync_goal_progress（唯一实现）。"""
    sync_goal_progress(db, goal_id)


def _tool_create_task(db: Session, args: dict) -> dict:
    title = (args.get("title") or "").strip()
    if not title:
        return {"ok": False, "summary": "任务标题不能为空"}

    domain = args.get("domain") or "efficiency"
    if domain not in DOMAIN_LABELS:
        domain = "efficiency"
    priority = int(args.get("priority") or 2)
    priority = min(4, max(1, priority))
    due = _as_date(args.get("due_date"))
    goal_id = args.get("goal_id")

    task = Task(
        title=title[:160],
        domain=domain,
        priority=priority,
        due_date=due,
        xp_reward=int(args.get("xp_reward") or DEFAULT_TASK_XP),
        goal_id=int(goal_id) if goal_id else None,
    )
    db.add(task)
    db.commit()
    db.refresh(task)

    bits = [f"领域 {DOMAIN_LABELS[domain]}", PRIORITY_LABELS[priority]]
    if due:
        bits.append(f"截止 {due.isoformat()}")
    bits.append(f"+{task.xp_reward} XP")
    return {
        "ok": True,
        "summary": f"创建任务「{task.title}」（{' · '.join(bits)}）",
        "data": {"task_id": task.id, "title": task.title, "due_date": due.isoformat() if due else None},
        "after": {"task_id": task.id, "status": task.status},
    }


def _tool_create_goal(db: Session, args: dict) -> dict:
    """新建目标。目标反推（F）的第一步，之后的任务会挂到它下面。"""
    title = (args.get("title") or "").strip()
    if not title:
        return {"ok": False, "summary": "目标得有个名字"}

    domain = args.get("domain") if args.get("domain") in DOMAIN_LABELS else "knowledge"
    target = _as_date(args.get("target_date")) if args.get("target_date") else None
    goal = Goal(
        title=title[:128],
        domain=domain,
        description=(args.get("description") or "").strip()[:500],
        target_date=target,
        status="active",
        progress=0,
    )
    db.add(goal)
    db.commit()
    db.refresh(goal)

    bits = [f"领域 {DOMAIN_LABELS[domain]}"]
    if target:
        bits.append(f"目标日 {target.isoformat()}")
    return {
        "ok": True,
        "summary": f"新建目标「{goal.title}」（{' · '.join(bits)}）",
        "data": {"goal_id": goal.id, "title": goal.title},
        "after": {"goal_id": goal.id, "status": goal.status},
    }


def _tool_create_habit(db: Session, args: dict) -> dict:
    """新建习惯。目标反推里用来配「支撑这个目标的日常动作」。"""
    name = (args.get("name") or args.get("title") or "").strip()
    if not name:
        return {"ok": False, "summary": "习惯得有个名字"}

    domain = args.get("domain") if args.get("domain") in DOMAIN_LABELS else "health"
    per_week = int(args.get("target_per_week") or 7)
    per_week = min(7, max(1, per_week))
    habit = Habit(
        name=name[:96],
        domain=domain,
        icon=(args.get("icon") or "✅")[:8],
        frequency="weekly" if per_week < 7 else "daily",
        target_per_week=per_week,
    )
    db.add(habit)
    db.commit()
    db.refresh(habit)

    return {
        "ok": True,
        "summary": f"新建习惯「{habit.name}」（每周 {per_week} 次）",
        "data": {"habit_id": habit.id, "name": habit.name},
        "after": {"habit_id": habit.id},
    }


def _tool_complete_task(db: Session, args: dict) -> dict:
    task, err, candidates = _find_task(db, args)
    if not task:
        if candidates:
            # 已经做完的不用再列出来让用户点
            pending = [c for c in candidates if c.status != "done"]
            if len(pending) == 1:
                # 只剩一个候选就不必让用户点了
                return _tool_complete_task(db, {**args, "task_id": pending[0].id})
            if pending:
                return _need_choice("task", pending, err)
            return {
                "ok": False,
                "summary": f"匹配到的 {len(candidates)} 个任务都已经完成了",
            }
        return {"ok": False, "summary": err}
    if task.status == "done":
        return {"ok": True, "summary": f"「{task.title}」之前已经完成过了，没有重复加 XP", "data": {"task_id": task.id}}

    before = {"status": task.status}
    task.status = "done"
    task.completed_at = datetime.now()
    db.commit()
    db.refresh(task)

    _user, level_up, new_level = add_xp(db, task.xp_reward)
    _sync_goal(db, task.goal_id)

    from .orchestrator import dispatch

    dispatch(
        db,
        "task.completed",
        f"完成任务：{task.title}",
        {"task_id": task.id, "title": task.title, "domain": task.domain, "xp": task.xp_reward},
    )

    tail = f"，升级到 Lv.{new_level}" if level_up else ""
    return {
        "ok": True,
        "summary": f"完成任务「{task.title}」+{task.xp_reward} XP{tail}",
        "data": {"task_id": task.id, "xp": task.xp_reward, "level_up": level_up},
        "before": before,
        "after": {"status": "done", "task_id": task.id},
    }


def _tool_reschedule_task(db: Session, args: dict) -> dict:
    task, err, candidates = _find_task(db, args)
    if not task:
        if candidates:
            return _need_choice("task", candidates, err)
        return {"ok": False, "summary": err}
    due = _as_date(args.get("due_date"))
    if not due:
        return {"ok": False, "summary": "没听出要改到哪一天，可以说「改到 11-07」或「挪到周六」"}

    before = task.due_date.isoformat() if task.due_date else "无"
    task.due_date = due
    if task.status == "done":
        task.status = "todo"
        task.completed_at = None
    db.commit()
    db.refresh(task)

    return {
        "ok": True,
        "summary": f"「{task.title}」截止日 {before} → {due.isoformat()}",
        "data": {"task_id": task.id, "due_date": due.isoformat()},
        "before": {"due_date": before},
        "after": {"due_date": due.isoformat(), "task_id": task.id},
    }


def _tool_set_priority(db: Session, args: dict) -> dict:
    task, err, candidates = _find_task(db, args)
    if not task:
        if candidates:
            return _need_choice("task", candidates, err)
        return {"ok": False, "summary": err}
    level = int(args.get("priority") or 2)
    level = min(4, max(1, level))
    before = task.priority
    task.priority = level
    db.commit()
    return {
        "ok": True,
        "summary": f"「{task.title}」优先级 P{before} → P{level}",
        "data": {"task_id": task.id, "priority": level},
        "before": {"priority": before},
        "after": {"priority": level, "task_id": task.id},
    }


def _tool_checkin_habit(db: Session, args: dict) -> dict:
    habit: Habit | None = None
    habit_id = args.get("habit_id")
    if habit_id:
        habit = db.get(Habit, int(habit_id))
    if habit is None:
        name = (args.get("name") or "").strip()
        if name:
            rows = db.scalars(select(Habit).where(Habit.name.like(f"%{name}%"))).all()
            if len(rows) == 1:
                habit = rows[0]
            elif len(rows) > 1:
                return _need_choice("habit", list(rows), f"匹配到 {len(rows)} 个习惯，选一个：")
    if habit is None:
        habits = db.scalars(select(Habit)).all()
        if habits:
            return _need_choice("habit", list(habits), "没认出是哪个习惯，选一个：")
        return {"ok": False, "summary": "还没有任何习惯，先建一个再打卡。"}

    today = date.today()
    exists = db.scalar(
        select(HabitLog).where(HabitLog.habit_id == habit.id, HabitLog.checkin_date == today)
    )
    if exists:
        return {
            "ok": True,
            "summary": f"「{habit.name}」今天已经打过卡了，连续 {habit.streak} 天不变",
            "data": {"habit_id": habit.id, "streak": habit.streak},
        }

    db.add(HabitLog(habit_id=habit.id, checkin_date=today, note=str(args.get("note") or "")))
    habit.total_checkins += 1
    habit.streak = habit.streak + 1 if habit.last_checkin == today - timedelta(days=1) else 1
    habit.best_streak = max(habit.best_streak, habit.streak)
    habit.last_checkin = today
    db.commit()
    db.refresh(habit)

    add_xp(db, CHECKIN_XP)

    from .orchestrator import dispatch

    dispatch(
        db,
        "habit.checkin",
        f"习惯打卡：{habit.name}（连续 {habit.streak} 天）",
        {"habit_id": habit.id, "name": habit.name, "streak": habit.streak},
    )

    return {
        "ok": True,
        "summary": f"「{habit.name}」打卡成功 · +{CHECKIN_XP} XP · 连续 {habit.streak} 天",
        "data": {"habit_id": habit.id, "streak": habit.streak, "xp": CHECKIN_XP},
        "after": {"streak": habit.streak, "last_checkin": today.isoformat(), "habit_id": habit.id, "xp": CHECKIN_XP},
    }


def _tool_create_journal(db: Session, args: dict) -> dict:
    content = (args.get("content") or "").strip()
    if len(content) < 4:
        return {"ok": False, "summary": "日志内容太短，至少写一句话"}

    mood = min(5, max(1, int(args.get("mood") or 3)))
    energy = min(5, max(1, int(args.get("energy") or 3)))
    journal = Journal(
        title=(args.get("title") or content[:20])[:160],
        content=content,
        mood=mood,
        energy=energy,
        tags=str(args.get("tags") or ""),
    )
    db.add(journal)
    db.commit()
    db.refresh(journal)

    add_xp(db, JOURNAL_XP)

    from .orchestrator import dispatch

    dispatch(
        db,
        "journal.created",
        f"新增日志：{journal.title}",
        {"journal_id": journal.id, "mood": mood, "energy": energy},
    )

    return {
        "ok": True,
        "summary": f"记录日志「{journal.title}」（情绪 {mood}/5，精力 {energy}/5）+{JOURNAL_XP} XP",
        "data": {"journal_id": journal.id},
        "after": {"journal_id": journal.id, "xp": JOURNAL_XP},
    }


def _tool_list_tasks(db: Session, args: dict) -> dict:
    status = args.get("status") or "todo"
    limit = min(10, max(1, int(args.get("limit") or 5)))
    stmt = select(Task).order_by(
        Task.priority.asc(), Task.due_date.is_(None), Task.due_date.asc()
    )
    if status != "all":
        stmt = stmt.where(Task.status == status)
    rows = db.scalars(stmt.limit(limit)).all()
    if not rows:
        return {"ok": True, "summary": "没有符合条件的任务", "data": {"tasks": []}}
    items = [
        {
            "task_id": t.id,
            "title": t.title,
            "priority": t.priority,
            "due_date": t.due_date.isoformat() if t.due_date else None,
        }
        for t in rows
    ]
    return {
        "ok": True,
        "summary": f"查到 {len(items)} 项" + ("待办" if status == "todo" else "任务"),
        "data": {"tasks": items},
    }


def _tool_propose_plan(db: Session, args: dict) -> dict:
    """把多步写操作打包成一份待确认的计划，先不动数据。"""
    agent = args.get("_agent") or "planner"
    title = (args.get("title") or "执行计划").strip()[:120]
    summary = (args.get("summary") or "").strip()[:400]

    raw_steps = args.get("steps") or []
    if not isinstance(raw_steps, list):
        return {"ok": False, "summary": "steps 必须是数组"}

    steps: list[dict] = []
    for raw in raw_steps[:8]:
        if not isinstance(raw, dict):
            continue
        tool_name = str(raw.get("tool") or "")
        tool = TOOLS.get(tool_name)
        # 只收写动作：读工具没必要进计划，propose_plan 自己也不能套娃
        if tool is None or tool.risk == "read":
            continue
        step_args = raw.get("args") if isinstance(raw.get("args"), dict) else {}
        steps.append(
            {
                "tool": tool_name,
                "label": tool.label,
                "args": step_args,
                "desc": str(raw.get("desc") or tool.label)[:80],
            }
        )

    if not steps:
        return {"ok": False, "summary": "计划里没有可执行的动作，说说具体要改什么"}

    # 同一会话里重复提同一份计划（用户重发 / 模型重试）时复用，别堆一串待确认
    conv_id = args.get("_conversation_id")
    if conv_id:
        # 先把放太久没人管的清掉，否则会被一份僵尸计划一直吞掉新计划
        expire_stale(db)
        for old in db.scalars(
            select(Plan).where(Plan.conversation_id == conv_id, Plan.status == "pending")
        ):
            if old.steps == steps:
                return {
                    "ok": True,
                    "summary": f"计划已在等你确认（#{old.id}），{len(steps)} 步",
                    "data": {"plan_id": old.id, "steps": len(steps)},
                }

    plan = Plan(
        agent_code=agent,
        title=title,
        summary=summary,
        steps=steps,
        status="pending",
        conversation_id=args.get("_conversation_id"),
    )
    db.add(plan)
    db.commit()
    db.refresh(plan)

    return {
        "ok": True,
        "summary": f"拟好 {len(steps)} 步计划「{title}」，确认后我才动手",
        "data": {"plan_id": plan.id, "steps": [s["desc"] for s in steps]},
        "after": {"plan_id": plan.id, "status": "pending", "step_count": len(steps)},
    }


def _tool_weekly_stats(db: Session, args: dict) -> dict:
    series = weekly_series(db)
    # `weekly_series` 的字段是 day / date / xp / tasks。
    # 这里原来写的是 `tasks_done` 和 `checkins`——两个都不存在，所以这个工具
    # 从上线起每次调用都抛 KeyError，一直被对话层的降级逻辑掩盖着：
    # 用户看到的是「回答出来了」，实际走的是规则兜底，工具白挂在那里。
    done = sum(p["tasks"] for p in series)
    xp = sum(p["xp"] for p in series)
    week_ago = date.today() - timedelta(days=6)
    checkins = (
        db.scalar(select(func.count(HabitLog.id)).where(HabitLog.checkin_date >= week_ago)) or 0
    )
    return {
        "ok": True,
        "summary": f"近 7 天完成 {done} 项任务、{checkins} 次打卡、累计 {xp} XP",
        "data": {"tasks_done": done, "checkins": checkins, "xp": xp},
    }


def _tool_remember(db: Session, args: dict) -> dict:
    content = (args.get("content") or "").strip()
    if len(content) < 4:
        return {"ok": False, "summary": "要记的内容太短了，说具体一点"}
    scope = args.get("scope") or "agent"
    importance = float(args.get("importance") or 0.7)
    item = mem.remember(db, args.get("_agent") or "", content, scope=scope, importance=importance)
    label = "全局约束（所有 Agent 共享）" if item.scope == "global" else "私有记忆"
    return {
        "ok": True,
        "summary": f"记下了 · {label}：{item.content}",
        "data": {"memory_id": item.id, "scope": item.scope},
        "after": {"memory_id": item.id, "scope": item.scope},
    }


def _tool_handoff(db: Session, args: dict) -> dict:
    target = (args.get("target") or "").strip()
    reason = (args.get("reason") or "").strip()
    question = (args.get("question") or "").strip()
    source = args.get("_agent") or "system"

    if target not in AGENT_MAP:
        return {"ok": False, "summary": f"没有这个 Agent：{target}，可选：{'、'.join(AGENT_MAP)}"}
    if target == source:
        return {"ok": False, "summary": "不能转交给自己"}
    if not reason:
        return {"ok": False, "summary": "转交要说明原因，否则对方接不住"}

    target_agent = AGENT_MAP[target]
    source_name = AGENT_MAP.get(source, {}).get("name") or "系统"
    handoff_msg = f"【来自{source_name}的转交】{reason}。" + (f"{question}" if question else "")

    conv = Conversation(agent_code=target, title=f"转交 · {reason[:22]}")
    db.add(conv)
    db.commit()
    db.refresh(conv)

    db.add(Message(conversation_id=conv.id, role="user", content=handoff_msg))
    db.commit()

    from .orchestrator import run_agent

    run = run_agent(db, target, message=handoff_msg, trigger="handoff", use_llm=False, remember=False)
    db.add(
        Message(
            conversation_id=conv.id,
            role="assistant",
            content=run.output_text,
            engine=run.engine,
        )
    )
    conv.message_count = 2
    db.commit()

    preview = " ".join(run.output_text.split())[:90]
    return {
        "ok": True,
        "summary": f"已转交 {target_agent['name']}（{target_agent['role']}）：{reason}",
        "data": {
            "target": target,
            "conversation_id": conv.id,
            "preview": preview,
        },
        "after": {"target": target, "conversation_id": conv.id},
    }


# ---------------------------------------------------------------- 注册表
TOOLS: dict[str, Tool] = {
    "create_task": Tool(
        name="create_task",
        label="创建任务",
        description="新建一条待办任务。用户说「帮我记一下」「建个任务」「提醒我」时使用。",
        params={
            "title": {"type": "string", "desc": "任务标题，去掉时间和优先级修饰词", "required": True},
            "domain": {
                "type": "string",
                "desc": "所属领域",
                "enum": list(DOMAIN_LABELS.keys()),
            },
            "priority": {"type": "integer", "desc": "优先级 1 最高，4 最低", "enum": [1, 2, 3, 4]},
            "due_date": {"type": "string", "desc": "截止日期，格式 YYYY-MM-DD"},
        },
        handler=_tool_create_task,
        examples=["帮我记一下明天下午三点前写完接口文档", "建个任务：读《深度工作》第四章"],
    ),
    "create_goal": Tool(
        name="create_goal",
        label="创建目标",
        description="新建一个中长期目标。目标反推时先建目标，再把任务和习惯挂上去。",
        params={
            "title": {"type": "string", "desc": "目标名称，尽量具体可衡量", "required": True},
            "domain": {
                "type": "string",
                "desc": "所属领域",
                "enum": list(DOMAIN_LABELS.keys()),
            },
            "description": {"type": "string", "desc": "一句话说明达成标准"},
            "target_date": {"type": "string", "desc": "目标日期 YYYY-MM-DD"},
        },
        handler=_tool_create_goal,
        examples=["我想三个月跑完半马", "帮我建个目标：两个月内把 FastAPI 项目上线"],
    ),
    "create_habit": Tool(
        name="create_habit",
        label="创建习惯",
        description="新建一个要每天/每周重复的习惯。目标反推时用来配支撑动作。",
        params={
            "name": {"type": "string", "desc": "习惯名称，动词开头，具体到能立刻做", "required": True},
            "domain": {
                "type": "string",
                "desc": "所属领域",
                "enum": list(DOMAIN_LABELS.keys()),
            },
            "target_per_week": {"type": "integer", "desc": "每周目标次数 1-7，默认 7"},
            "icon": {"type": "string", "desc": "一个 emoji 图标"},
        },
        handler=_tool_create_habit,
        examples=["加个习惯：每天背 20 个单词", "每周跑三次步"],
    ),
    "complete_task": Tool(
        name="complete_task",
        label="完成任务",
        description="把任务标记为已完成并结算 XP。用户说「做完了」「完成了」「搞定」时使用。",
        params={
            "task_id": {"type": "integer", "desc": "任务 id，已知时优先传"},
            "title": {"type": "string", "desc": "任务标题关键词，不确定 id 时用"},
        },
        handler=_tool_complete_task,
        examples=["接口联调做完了", "把读第四章那个任务标记完成"],
    ),
    "reschedule_task": Tool(
        name="reschedule_task",
        label="调整截止日",
        description="修改任务的截止日期。用户说「挪到」「推迟到」「改到」时使用。",
        params={
            "task_id": {"type": "integer", "desc": "任务 id，已知时优先传"},
            "title": {"type": "string", "desc": "任务标题关键词"},
            "due_date": {"type": "string", "desc": "新的截止日期 YYYY-MM-DD", "required": True},
        },
        handler=_tool_reschedule_task,
        examples=["把跑步挪到周六", "接口文档推迟到 11-07"],
    ),
    "set_priority": Tool(
        name="set_priority",
        label="调整优先级",
        description="修改任务优先级。用户说「这个最重要」「优先级降到最低」时使用。",
        params={
            "task_id": {"type": "integer", "desc": "任务 id"},
            "title": {"type": "string", "desc": "任务标题关键词"},
            "priority": {"type": "integer", "desc": "1 最高 4 最低", "enum": [1, 2, 3, 4], "required": True},
        },
        handler=_tool_set_priority,
        examples=["把接口联调提到最高优先级"],
    ),
    "checkin_habit": Tool(
        name="checkin_habit",
        label="习惯打卡",
        description="给某个习惯打卡。用户说「打卡」「今天跑了」「完成了早起」时使用。",
        params={
            "habit_id": {"type": "integer", "desc": "习惯 id"},
            "name": {"type": "string", "desc": "习惯名称关键词"},
            "note": {"type": "string", "desc": "打卡备注"},
        },
        handler=_tool_checkin_habit,
        examples=["今天跑步打卡", "早起完成了"],
    ),
    "create_journal": Tool(
        name="create_journal",
        label="写日志",
        description="记录一条日志。用户说「记一下今天」「写日记」，或表达了明显的情绪状态时使用。",
        params={
            "content": {"type": "string", "desc": "日志正文", "required": True},
            "title": {"type": "string", "desc": "短标题"},
            "mood": {"type": "integer", "desc": "情绪 1-5", "enum": [1, 2, 3, 4, 5]},
            "energy": {"type": "integer", "desc": "精力 1-5", "enum": [1, 2, 3, 4, 5]},
            "tags": {"type": "string", "desc": "标签，逗号分隔，比如「复盘,工作」"},
        },
        handler=_tool_create_journal,
        examples=["记一下：今天很累，但把接口跑通了", "记一笔，标签写复盘"],
    ),
    "list_tasks": Tool(
        name="list_tasks",
        label="查询任务",
        description="查询任务列表。需要确认有哪些待办时先调用它，不要凭空猜测。",
        params={
            "status": {"type": "string", "desc": "todo / done / all", "enum": ["todo", "done", "all"]},
            "limit": {"type": "integer", "desc": "返回条数，最多 10"},
        },
        handler=_tool_list_tasks,
        risk="read",
        examples=["我还有哪些没做"],
    ),
    "remember": Tool(
        name="remember",
        label="记住",
        description=(
            "把用户的身体限制、稳定偏好、重要事实写进长期记忆。"
            "scope=global 表示所有 Agent 都要遵守的硬约束（例如「膝盖有伤不能跑步」）。"
            "用户说「记住」「以后别」「我对…过敏」时使用。"
        ),
        params={
            "content": {"type": "string", "desc": "一句话事实，第三人称陈述", "required": True},
            "scope": {
                "type": "string",
                "desc": "global = 所有 Agent 共享；agent = 只有你知道",
                "enum": ["global", "agent"],
            },
            "importance": {"type": "number", "desc": "重要度 0-1，硬约束给 0.9"},
        },
        handler=_tool_remember,
        examples=["记住：我膝盖有伤，不能跑步", "以后别给我排早上 7 点前的事"],
    ),
    "handoff": Tool(
        name="handoff",
        label="转交",
        description=(
            "把议题转交给更合适的 Agent，对方会立刻给出回应。"
            "例如健康问题导致计划不可行时，守夜可以转交给日程规划师重排。"
        ),
        params={
            "target": {
                "type": "string",
                "desc": "目标 Agent",
                "enum": list(AGENT_MAP.keys()),
                "required": True,
            },
            "reason": {"type": "string", "desc": "为什么要转交，一句话", "required": True},
            "question": {"type": "string", "desc": "希望对方处理什么"},
        },
        handler=_tool_handoff,
        examples=["把我的计划转给阿序重排", "这个问题交给持盈看"],
    ),
    "weekly_stats": Tool(
        name="weekly_stats",
        label="查询周数据",
        description="查询近 7 天的完成数、打卡数、XP。回答「这周怎么样」之前先调用它。",
        params={},
        handler=_tool_weekly_stats,
        risk="read",
        examples=["我这周表现怎么样"],
    ),
    "propose_plan": Tool(
        name="propose_plan",
        label="拟定计划",
        description=(
            "当用户一次要求做多件事（3 个及以上写操作，例如「帮我把这周排好」「把不重要的都降级」）时，"
            "先调用它把计划列出来，等用户点确认。不要自己逐个直接执行。"
        ),
        params={
            "title": {"type": "string", "desc": "计划标题，8 字以内", "required": True},
            "summary": {"type": "string", "desc": "一句话说明这个计划要达成什么"},
            "steps": {
                "type": "array",
                "desc": "步骤列表，每步 {tool: 工具名, args: 该工具参数, desc: 给人看的一句话}",
                "required": True,
                "items": {
                    "type": "object",
                    "properties": {
                        "tool": {"type": "string"},
                        "args": {"type": "object"},
                        "desc": {"type": "string"},
                    },
                    "required": ["tool", "desc"],
                },
            },
        },
        handler=_tool_propose_plan,
        risk="read",
        examples=["帮我把这周排好", "把不重要的任务都降一级"],
    ),
}


def to_openai_tools() -> list[dict]:
    return [t.schema() for t in TOOLS.values()]


def catalog() -> list[dict]:
    return [
        {
            "name": t.name,
            "label": t.label,
            "description": t.description,
            "risk": t.risk,
            "examples": t.examples,
        }
        for t in TOOLS.values()
    ]


def run(db: Session, name: str, args: dict) -> dict:
    """执行工具，永不抛异常——失败也要变成一句人话返回给模型。"""
    tool = TOOLS.get(name)
    if tool is None:
        return {"ok": False, "summary": f"没有这个工具：{name}"}
    try:
        result = tool.handler(db, args or {})
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        return {"ok": False, "summary": f"执行出错：{exc}"}
    result.setdefault("data", {})
    return result


# ---------------------------------------------------------------- 撤销
def _undo_create_task(db: Session, args: dict, before: dict | None, after: dict | None) -> dict:
    task = db.get(Task, int((after or {}).get("task_id") or 0))
    if not task:
        return {"ok": False, "summary": "任务已经不存在了"}
    title = task.title
    db.delete(task)
    db.commit()
    return {"ok": True, "summary": f"已撤销：删除任务「{title}」"}


def _undo_complete_task(db: Session, args: dict, before: dict | None, after: dict | None) -> dict:
    task = db.get(Task, int((after or {}).get("task_id") or 0))
    if not task:
        return {"ok": False, "summary": "任务已经不存在了"}
    task.status = (before or {}).get("status") or "todo"
    task.completed_at = None
    db.commit()
    add_xp(db, -task.xp_reward)
    _sync_goal(db, task.goal_id)
    return {
        "ok": True,
        "summary": f"已撤销：把「{task.title}」退回未完成，扣回 {task.xp_reward} XP",
    }


def _undo_reschedule_task(db: Session, args: dict, before: dict | None, after: dict | None) -> dict:
    task = db.get(Task, int((after or {}).get("task_id") or 0))
    if not task:
        return {"ok": False, "summary": "任务已经不存在了"}
    raw = (before or {}).get("due_date")
    task.due_date = None if raw in (None, "无", "") else _as_date(raw)
    db.commit()
    return {"ok": True, "summary": f"已撤销：「{task.title}」截止日恢复为 {raw or '无'}"}


def _undo_set_priority(db: Session, args: dict, before: dict | None, after: dict | None) -> dict:
    task = db.get(Task, int((after or {}).get("task_id") or 0))
    if not task:
        return {"ok": False, "summary": "任务已经不存在了"}
    task.priority = int((before or {}).get("priority") or 2)
    db.commit()
    return {"ok": True, "summary": f"已撤销：「{task.title}」优先级恢复为 P{task.priority}"}


def _undo_checkin_habit(db: Session, args: dict, before: dict | None, after: dict | None) -> dict:
    habit = db.get(Habit, int((after or {}).get("habit_id") or 0))
    if not habit:
        return {"ok": False, "summary": "习惯已经不存在了"}
    today = date.today()
    log = db.scalar(
        select(HabitLog).where(HabitLog.habit_id == habit.id, HabitLog.checkin_date == today)
    )
    if not log:
        return {"ok": False, "summary": "今天的打卡记录已经不在了"}
    db.delete(log)
    habit.total_checkins = max(0, habit.total_checkins - 1)
    db.commit()

    logs = db.scalars(
        select(HabitLog)
        .where(HabitLog.habit_id == habit.id)
        .order_by(HabitLog.checkin_date.desc())
    ).all()
    dates = {row.checkin_date for row in logs}
    habit.last_checkin = logs[0].checkin_date if logs else None
    streak = 0
    cursor = habit.last_checkin
    while cursor and cursor in dates:
        streak += 1
        cursor = cursor - timedelta(days=1)
    habit.streak = streak
    db.commit()
    add_xp(db, -int((after or {}).get("xp") or CHECKIN_XP))
    return {"ok": True, "summary": f"已撤销：「{habit.name}」今日打卡已取消，连续天数回到 {streak} 天"}


def _undo_create_journal(db: Session, args: dict, before: dict | None, after: dict | None) -> dict:
    journal = db.get(Journal, int((after or {}).get("journal_id") or 0))
    if not journal:
        return {"ok": False, "summary": "日志已经不存在了"}
    title = journal.title
    db.delete(journal)
    db.commit()
    add_xp(db, -int((after or {}).get("xp") or JOURNAL_XP))
    return {"ok": True, "summary": f"已撤销：删除日志「{title}」"}


def _undo_create_goal(db: Session, args: dict, before: dict | None, after: dict | None) -> dict:
    goal = db.get(Goal, int((after or {}).get("goal_id") or 0))
    if not goal:
        return {"ok": False, "summary": "目标已经不存在了"}
    title = goal.title
    db.delete(goal)
    db.commit()
    return {"ok": True, "summary": f"已撤销：删除目标「{title}」"}


def _undo_create_habit(db: Session, args: dict, before: dict | None, after: dict | None) -> dict:
    habit = db.get(Habit, int((after or {}).get("habit_id") or 0))
    if not habit:
        return {"ok": False, "summary": "习惯已经不存在了"}
    name = habit.name
    db.delete(habit)
    db.commit()
    return {"ok": True, "summary": f"已撤销：删除习惯「{name}」"}


UNDO: dict[str, Callable[[Session, dict, dict | None, dict | None], dict]] = {
    "create_task": _undo_create_task,
    "create_goal": _undo_create_goal,
    "create_habit": _undo_create_habit,
    "complete_task": _undo_complete_task,
    "reschedule_task": _undo_reschedule_task,
    "set_priority": _undo_set_priority,
    "checkin_habit": _undo_checkin_habit,
    "create_journal": _undo_create_journal,
}


def can_undo(name: str) -> bool:
    return name in UNDO


def undo(db: Session, name: str, args: dict, before: dict | None, after: dict | None) -> dict:
    """按执行前快照回滚一次写操作。"""
    fn = UNDO.get(name)
    if fn is None:
        return {"ok": False, "summary": f"「{name}」不支持撤销"}
    try:
        return fn(db, args or {}, before or {}, after or {})
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        return {"ok": False, "summary": f"撤销失败：{exc}"}
