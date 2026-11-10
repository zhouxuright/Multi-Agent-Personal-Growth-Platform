"""清理测试残留数据，保留演示数据。

跑验证脚本（verify_p*.py / smoke_test.py）会在库里堆下大量「计划已撤销 / 会话只有一轮 /
执行记录」这类痕迹。它们不影响功能，但会让 UI 看起来像刚打完一场仗。

默认 **dry-run**，只打印清单，不动数据。确认后加 `--apply` 才真删。

    cd backend
    .venv\\Scripts\\python scripts/prune_test_data.py            # 看清单
    .venv\\Scripts\\python scripts/prune_test_data.py --apply    # 执行

保留策略（都是「留最新几条当演示」）：
- plans        只删 undone / cancelled / expired，留最新 3 条
- conversations 删空会话与标题含「测试 / 冒烟」的，再留最新 8 条
- messages     随会话一起删（外键 CASCADE，这里显式删避免依赖 DB 设置）
- agent_runs   留最新 80 条
- notifications 留未读 + 最新 10 条
- triggers     删掉名字含测试词的自建规则，内置五条一律保留
- decisions    每种类型只留最新几条，指向已删计划的记录一并清掉
- time_blocks  只留最近两天，更早的日程已经没参考价值
- tasks        删标题含测试词的任务（批量录入验证会造一批）
- goals        删标题含测试词的目标（访谈验证会造一批空目标）
- interview_gaps 删标题含测试词的，以及指向已删目标/习惯的孤儿记录
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import delete, func, or_, select, update  # noqa: E402

from app.database import SessionLocal  # noqa: E402
from app.models import (  # noqa: E402
    AgentRun,
    Conversation,
    Decision,
    Goal,
    Habit,
    InterviewGap,
    Memory,
    Message,
    Notification,
    Plan,
    Task,
    TimeBlock,
    Trigger,
)

KEEP_PLANS = 3
KEEP_CONVS = 12
KEEP_RUNS = 80
KEEP_NOTES = 10
# 每种决策类型留几条。排序和干预是一次性的，留太多只是噪声；
# 拆解和会诊能看出判断质量，多留一些。
KEEP_DECISIONS = {"sort": 6, "decompose": 8, "consult": 8, "intervene": 8, "plan": 6}
TEST_TITLE_WORDS = ("测试", "冒烟", "验证", "【测试】")


def plan_targets(db) -> list[int]:
    """删掉所有测试计划；剩下已撤销/已取消/已过期的只留最新几条当演示。

    不能只按 id 截断 —— 反复跑冒烟时最新几条恰好都是「冒烟测试计划」，
    按时间留下的全是垃圾。
    """
    rows = db.execute(select(Plan.id, Plan.title, Plan.status).order_by(Plan.id.desc())).all()
    doomed: list[int] = []
    kept = 0
    for pid, title, status in rows:
        if any(w in (title or "") for w in TEST_TITLE_WORDS):
            doomed.append(pid)
            continue
        if status == "pending":
            continue
        kept += 1
        if kept > KEEP_PLANS:
            doomed.append(pid)
    return doomed


def conversation_targets(db) -> list[int]:
    """删空会话、测试会话、以及「标题重复」的旧副本。

    不能简单按「留最新 N 条」—— 反复跑冒烟会连续产生同一批测试会话，
    按时间截断留下的全是测试数据。按标题去重才能留下真正不同的对话。
    """
    rows = db.execute(
        select(Conversation.id, Conversation.title, Conversation.message_count).order_by(
            Conversation.id.desc()
        )
    ).all()
    doomed: list[int] = []
    seen: set[str] = set()
    kept = 0
    for cid, title, count in rows:
        key = (title or "").strip()
        if not count or any(w in key for w in TEST_TITLE_WORDS):
            doomed.append(cid)
            continue
        if key in seen or kept >= KEEP_CONVS:
            doomed.append(cid)
            continue
        seen.add(key)
        kept += 1
    return doomed


def run_targets(db) -> list[int]:
    rows = db.scalars(select(AgentRun.id).order_by(AgentRun.id.desc())).all()
    return list(rows[KEEP_RUNS:])


def notification_targets(db) -> list[int]:
    rows = db.execute(
        select(Notification.id, Notification.read).order_by(Notification.id.desc())
    ).all()
    kept_read = 0
    doomed: list[int] = []
    for nid, read in rows:
        if not read:
            continue
        kept_read += 1
        if kept_read > KEEP_NOTES:
            doomed.append(nid)
    return doomed


def trigger_targets(db) -> list[int]:
    """只删测试自建的规则。内置五条是功能的一部分，删了界面上就空了。"""
    rows = db.execute(select(Trigger.id, Trigger.name, Trigger.builtin)).all()
    return [
        tid for tid, name, builtin in rows if not builtin and any(w in (name or "") for w in TEST_TITLE_WORDS)
    ]


def decision_targets(db, doomed_plans: list[int]) -> list[int]:
    """每种类型只留最新几条；指向已删计划的记录也一并清掉。

    不清的话，冒烟跑十次就会堆出十几条一模一样的「目标停滞一周」干预记录，
    采纳率统计会被这些重复样本带偏。
    """
    doomed: list[int] = []
    for kind, keep in KEEP_DECISIONS.items():
        ids = list(
            db.scalars(
                select(Decision.id).where(Decision.kind == kind).order_by(Decision.id.desc())
            ).all()
        )
        doomed.extend(ids[keep:])
    # 光按数量留不够：冒烟刚跑完，最新几条恰好都是「冒烟测试：逾期任务」。
    # 标题带测试词的一律清掉，否则界面上会一直挂着一份假规则名。
    cond = or_(*[Decision.title.like(f"%{w}%") for w in TEST_TITLE_WORDS])
    doomed.extend(db.scalars(select(Decision.id).where(cond)).all())
    if doomed_plans:
        doomed.extend(
            db.scalars(
                select(Decision.id).where(
                    Decision.ref_type == "plan", Decision.ref_id.in_(doomed_plans)
                )
            ).all()
        )
    return sorted(set(doomed))


def memory_targets(db) -> list[int]:
    """验证脚本写进去的记忆：软删除（归档），不硬删 —— 捞得回来。"""
    cond = or_(*[Memory.content.like(f"%{w}%") for w in TEST_TITLE_WORDS])
    return list(db.scalars(select(Memory.id).where(Memory.status == "active", cond)).all())


def block_targets(db) -> list[int]:
    """时间块是每天一次性的东西，留最近两天的就够看了。

    验证脚本会在当天反复排程，不清的话日视图里会堆一串
    「验证-专注块」「验证-并行」，用户第二天打开就是垃圾。
    """
    cutoff = datetime.now() - timedelta(days=2)
    return list(db.scalars(select(TimeBlock.id).where(TimeBlock.start_at < cutoff)).all())


def bulk_task_targets(db) -> list[int]:
    """批量录入验证留下的任务（标题带验证词的）。"""
    cond = or_(*[Task.title.like(f"%{w}%") for w in TEST_TITLE_WORDS])
    return list(db.scalars(select(Task.id).where(cond)).all())


def goal_targets(db) -> list[int]:
    """访谈验证会建一批「空目标 / 静默测试」来触发缺口探测器，跑完不删就留在目标列表里。

    只删标题带测试词的 —— 用户自己的目标哪怕状态是 done 也不能动。
    """
    cond = or_(*[Goal.title.like(f"%{w}%") for w in TEST_TITLE_WORDS])
    return list(db.scalars(select(Goal.id).where(cond)).all())


def gap_targets(db, doomed_goals: list[int]) -> list[int]:
    """访谈记录里四类要清：标题带测试词的、subject 指向已不存在实体的孤儿、
    subject 指向「这一轮就要删掉的目标」的（删完就变孤儿）、
    以及同主体同结果的重复回答。

    孤儿是必然会出现的 —— `InterviewGap.subject` 是字符串（形如 `goal:125`），
    没有外键，所以目标被删时数据库不会替我们级联。不清的话「处理记录」里
    会一直挂着一条指向空目标的问题，看起来像 Agent 在问一个不存在的东西。

    重复回答同理：验证脚本每跑一次就答一遍同一个缺口，跑七次「处理记录」里就是
    七条一模一样的「记账 → 改为每周 3 次」，看起来像功能坏了。只留最新那条。
    """
    doomed: list[int] = []
    cond = or_(*[InterviewGap.title.like(f"%{w}%") for w in TEST_TITLE_WORDS])
    doomed.extend(db.scalars(select(InterviewGap.id).where(cond)).all())

    live = {
        "goal": set(db.scalars(select(Goal.id)).all()) - set(doomed_goals),
        "habit": set(db.scalars(select(Habit.id)).all()),
        "task": set(db.scalars(select(Task.id)).all()),
    }
    rows = db.execute(
        select(InterviewGap.id, InterviewGap.subject, InterviewGap.status,
               InterviewGap.answer_key, InterviewGap.result)
    ).all()
    seen: set[tuple] = set()
    for gid, subject, status, key, result in sorted(rows, reverse=True):  # 倒序 = 新的在前
        kind, _, raw = (subject or "").partition(":")
        # 解析不出来的（没有冒号、id 不是数字）同样当孤儿处理，反正点开也没内容
        if not (kind in live and raw.isdigit() and int(raw) in live[kind]):
            doomed.append(gid)
            continue
        if status != "answered":
            continue
        sig = (subject, key, result)
        if sig in seen:
            doomed.append(gid)
        else:
            seen.add(sig)
    return sorted(set(doomed))


def main() -> int:
    apply = "--apply" in sys.argv
    db = SessionLocal()
    try:
        plans = plan_targets(db)
        convs = conversation_targets(db)
        msgs = (
            db.scalar(select(func.count(Message.id)).where(Message.conversation_id.in_(convs)))
            if convs
            else 0
        ) or 0
        runs = run_targets(db)
        notes = notification_targets(db)
        mems = memory_targets(db)
        trigs = trigger_targets(db)
        decs = decision_targets(db, plans)
        blks = block_targets(db)
        btasks = bulk_task_targets(db)
        gls = goal_targets(db)
        gaps = gap_targets(db, gls)

        print(f"{'执行' if apply else '预览（加 --apply 才会真删）'}")
        print(f"  plans         删 {len(plans):4} 条（测试计划全删，其余留 {KEEP_PLANS} 条）")
        print(f"  conversations 删 {len(convs):4} 条（留 {KEEP_CONVS} 条不重名的非空会话）")
        print(f"  messages      删 {msgs:4} 条（随会话）")
        print(f"  agent_runs    删 {len(runs):4} 条（留最新 {KEEP_RUNS} 条）")
        print(f"  notifications 删 {len(notes):4} 条（留未读 + 最新 {KEEP_NOTES} 条已读）")
        print(f"  memories      归档 {len(mems):2} 条（含测试词的，软删除可捞回）")
        print(f"  triggers      删 {len(trigs):4} 条（自建的测试规则，内置五条不动）")
        print(f"  decisions     删 {len(decs):4} 条（每种类型只留最新几条）")
        print(f"  time_blocks   删 {len(blks):4} 条（两天前的日程）")
        print(f"  tasks         删 {len(btasks):4} 条（标题含测试词）")
        print(f"  goals         删 {len(gls):4} 条（标题含测试词）")
        print(f"  interview_gaps 删 {len(gaps):3} 条（测试词 + 指向已删实体的孤儿）")

        if not apply:
            print("\n预览结束，未改动任何数据。")
            return 0

        if msgs:
            db.execute(delete(Message).where(Message.conversation_id.in_(convs)))
        if convs:
            db.execute(delete(Conversation).where(Conversation.id.in_(convs)))
        if plans:
            db.execute(delete(Plan).where(Plan.id.in_(plans)))
        if runs:
            db.execute(delete(AgentRun).where(AgentRun.id.in_(runs)))
        if notes:
            db.execute(delete(Notification).where(Notification.id.in_(notes)))
        if mems:
            db.execute(
                update(Memory).where(Memory.id.in_(mems)).values(status="archived")
            )
        if trigs:
            db.execute(delete(Trigger).where(Trigger.id.in_(trigs)))
        if decs:
            db.execute(delete(Decision).where(Decision.id.in_(decs)))
        if blks:
            db.execute(delete(TimeBlock).where(TimeBlock.id.in_(blks)))
        if btasks:
            db.execute(delete(Task).where(Task.id.in_(btasks)))
        if gaps:
            db.execute(delete(InterviewGap).where(InterviewGap.id.in_(gaps)))
        if gls:
            db.execute(delete(Goal).where(Goal.id.in_(gls)))
        db.commit()

        left = {
            "plans": db.scalar(select(func.count(Plan.id))),
            "conversations": db.scalar(select(func.count(Conversation.id))),
            "messages": db.scalar(select(func.count(Message.id))),
            "agent_runs": db.scalar(select(func.count(AgentRun.id))),
            "notifications": db.scalar(select(func.count(Notification.id))),
            "memories(active)": db.scalar(
                select(func.count(Memory.id)).where(Memory.status == "active")
            ),
            "triggers": db.scalar(select(func.count(Trigger.id))),
            "decisions": db.scalar(select(func.count(Decision.id))),
            "goals": db.scalar(select(func.count(Goal.id))),
            "interview_gaps": db.scalar(select(func.count(InterviewGap.id))),
        }
        print("\n清理后剩余：" + " · ".join(f"{k} {v}" for k, v in left.items()))
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
