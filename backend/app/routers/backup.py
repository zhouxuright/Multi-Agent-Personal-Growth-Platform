"""数据备份：全量导出，保证数据可携带、不被平台绑架。

三个出口：
- /summary  备份概况（各表条数、时间跨度），用于前端展示
- /export   完整 JSON（含 schema 版本号），可直接再导入
- /markdown 人可读的 Markdown 归档，适合长期保存与迁移
"""
from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from sqlalchemy import func, inspect, select
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import (
    Agent,
    AgentRun,
    Automation,
    Conversation,
    Debate,
    Event,
    Goal,
    Habit,
    HabitLog,
    Insight,
    Journal,
    Memory,
    Message,
    Notification,
    Task,
    User,
)
from ..schemas import Envelope
from ..tenancy import current_user_id
from .common import ok

router = APIRouter(prefix="/backup", tags=["backup"])

SCHEMA_VERSION = 1

# 导出顺序按外键依赖排列，便于将来做导入
TABLES: list[tuple[str, Any, str]] = [
    ("users", User, "用户"),
    ("agents", Agent, "Agent 配置"),
    ("goals", Goal, "目标"),
    ("tasks", Task, "任务"),
    ("habits", Habit, "习惯"),
    ("habit_logs", HabitLog, "习惯打卡"),
    ("journals", Journal, "日志"),
    ("agent_runs", AgentRun, "Agent 执行记录"),
    ("memories", Memory, "长期记忆"),
    ("insights", Insight, "洞察"),
    ("events", Event, "事件流"),
    ("conversations", Conversation, "会话"),
    ("messages", Message, "消息"),
    ("notifications", Notification, "通知"),
    ("debates", Debate, "圆桌讨论"),
    ("automations", Automation, "自动化规则"),
]


def _jsonable(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat(sep=" ") if isinstance(value, datetime) else value.isoformat()
    return value


# 永远不进备份文件的列。密码哈希导出没有任何用处，但一旦流出去就是
# 一份可离线爆破的字典——哪怕是用户自己的备份，也没有理由带上它。
SENSITIVE_COLUMNS = {"password_hash"}


def _scoped(stmt, model: Any):
    """给不在租户过滤器范围内的表补上用户条件。

    `User` 和 `Agent` 都不在 `TENANT_MODELS` 里：Agent 是平台花名册（该全量），
    但 User 必须限定成自己——否则一个用户导出备份，会拿到**全站所有账号的
    邮箱和密码哈希**。
    """
    if model is User:
        uid = current_user_id()
        stmt = stmt.where(User.id == (uid if uid is not None else 1))
    return stmt


def _dump_rows(db: Session, model: Any) -> list[dict]:
    cols = [c.key for c in inspect(model).columns if c.key not in SENSITIVE_COLUMNS]
    rows = db.scalars(_scoped(select(model).order_by(model.id), model)).all()
    out = []
    for row in rows:
        out.append({c: _jsonable(getattr(row, c)) for c in cols})
    return out


def _counts(db: Session) -> dict[str, int]:
    out: dict[str, int] = {}
    for name, model, _ in TABLES:
        out[name] = db.scalar(_scoped(select(func.count(model.id)), model)) or 0
    return out


@router.get("/summary", response_model=Envelope[dict])
def summary(db: Session = Depends(get_db)):
    counts = _counts(db)
    user = db.scalars(_scoped(select(User), User).limit(1)).first()
    first_task = db.scalar(select(func.min(Task.created_at)))
    last_event = db.scalar(select(func.max(Event.created_at)))
    last_run = db.scalar(select(func.max(AgentRun.created_at)))
    last_activity = max([t for t in (last_event, last_run) if t], default=None)
    return ok(
        {
            "schema_version": SCHEMA_VERSION,
            "user": user.name if user else "",
            "counts": counts,
            "total_rows": sum(counts.values()),
            "since": _jsonable(first_task) if first_task else None,
            "last_activity": _jsonable(last_activity) if last_activity else None,
            "formats": ["json", "markdown"],
        }
    )


@router.get("/export")
def export_json(db: Session = Depends(get_db)):
    """下载完整 JSON 备份。"""
    payload = {
        "schema_version": SCHEMA_VERSION,
        "app": "LifeOS",
        "exported_at": datetime.now().isoformat(sep=" ", timespec="seconds"),
        "tables": {},
    }
    for name, model, _label in TABLES:
        payload["tables"][name] = _dump_rows(db, model)

    body = json.dumps(payload, ensure_ascii=False, indent=2)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    return Response(
        content=body.encode("utf-8"),
        media_type="application/json; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="lifeos-backup-{stamp}.json"'
        },
    )


def _md_list(items: list[str], empty: str = "_暂无_") -> str:
    return "\n".join(items) if items else empty


@router.get("/markdown")
def export_markdown(db: Session = Depends(get_db)):
    """下载人可读的 Markdown 归档。"""
    user = db.scalars(_scoped(select(User), User).limit(1)).first()
    counts = _counts(db)
    now = datetime.now()
    L: list[str] = []

    L.append(f"# LifeOS 数据归档 · {user.name if user else '我'}")
    L.append("")
    L.append(
        f"> 导出时间：{now.strftime('%Y-%m-%d %H:%M')}　|　"
        f"数据表 {len(TABLES)} 张，共 {sum(counts.values())} 条记录"
    )
    L.append("")
    if user:
        L.append(f"- 等级：Lv.{user.level}　XP：{user.xp}　座右铭：{user.motto}")
        L.append("")

    # 目标
    L.append("## 一、目标")
    L.append("")
    goals = db.scalars(select(Goal).order_by(Goal.id)).all()
    gmap = {g.id: g.title for g in goals}
    L.append(
        _md_list(
            [
                f"- **{g.title}**（{g.domain}）进度 {g.progress}%　"
                f"{g.created_at.strftime('%Y-%m-%d')} → {g.target_date or '未定'}"
                + (f"\n  > {g.description}" if g.description else "")
                for g in goals
            ]
        )
    )
    L.append("")

    # 任务
    L.append("## 二、任务")
    L.append("")
    tasks = db.scalars(select(Task).order_by(Task.id)).all()
    done = [t for t in tasks if t.status == "done"]
    todo = [t for t in tasks if t.status != "done"]
    L.append(f"完成 {len(done)} / 共 {len(tasks)} 条。")
    L.append("")
    L.append("### 已完成")
    L.append("")
    L.append(
        _md_list(
            [
                f"- [x] {t.title}　`{t.domain}`　+{t.xp_reward} XP"
                + (f"　（{t.due_date}）" if t.due_date else "")
                for t in done
            ]
        )
    )
    L.append("")
    L.append("### 进行中")
    L.append("")
    L.append(
        _md_list(
            [
                f"- [ ] {t.title}　`{t.domain}`　P{t.priority}"
                + (f"　截止 {t.due_date}" if t.due_date else "")
                + (f"　所属目标：{gmap.get(t.goal_id, '')}" if t.goal_id else "")
                for t in todo
            ]
        )
    )
    L.append("")

    # 习惯
    L.append("## 三、习惯与打卡")
    L.append("")
    habits = db.scalars(select(Habit).order_by(Habit.id)).all()
    logs = db.scalars(select(HabitLog).order_by(HabitLog.checkin_date.desc())).all()
    by_habit: dict[int, list[HabitLog]] = {}
    for lg in logs:
        by_habit.setdefault(lg.habit_id, []).append(lg)
    for h in habits:
        hl = by_habit.get(h.id, [])
        L.append(
            f"### {h.icon} {h.name}　`{h.domain}`"
        )
        L.append("")
        L.append(
            f"- 当前连续 {h.streak} 天　最佳 {h.best_streak} 天　"
            f"累计 {h.total_checkins} 次　周目标 {h.target_per_week} 次"
        )
        if hl:
            recent = "、".join(lg.checkin_date.isoformat() for lg in hl[:14])
            L.append(f"- 最近打卡：{recent}")
        L.append("")

    # 日志
    L.append("## 四、日志")
    L.append("")
    journals = db.scalars(select(Journal).order_by(Journal.created_at.desc())).all()
    for j in journals:
        L.append(f"### {j.title}")
        L.append("")
        L.append(
            f"> {j.created_at.strftime('%Y-%m-%d %H:%M')}　情绪 {j.mood}/5　精力 {j.energy}/5"
            + (f"　标签：{j.tags}" if j.tags else "")
        )
        L.append("")
        L.append(j.content)
        L.append("")
        if j.ai_reply:
            L.append("**照见 · 回应**")
            L.append("")
            L.append(j.ai_reply)
            L.append("")
    if not journals:
        L.append("_暂无_")
        L.append("")

    # 洞察
    L.append("## 五、洞察与周报")
    L.append("")
    insights = db.scalars(select(Insight).order_by(Insight.created_at.desc())).all()
    for it in insights:
        L.append(f"### {it.title}")
        L.append("")
        L.append(f"> {it.period}　{it.created_at.strftime('%Y-%m-%d %H:%M')}")
        L.append("")
        L.append(it.content)
        L.append("")
    if not insights:
        L.append("_暂无_")
        L.append("")

    # 长期记忆
    L.append("## 六、Agent 长期记忆")
    L.append("")
    mems = db.scalars(select(Memory).order_by(Memory.importance.desc(), Memory.id)).all()
    L.append(
        _md_list(
            [
                f"- `{m.agent_code}`　[{m.kind}] 重要度 {m.importance:.2f}　{m.content}"
                for m in mems
            ]
        )
    )
    L.append("")

    # 圆桌
    L.append("## 七、Agent 圆桌讨论")
    L.append("")
    debates = db.scalars(select(Debate).order_by(Debate.id.desc())).all()
    for d in debates:
        L.append(f"### {d.topic}")
        L.append("")
        L.append(f"> {d.created_at.strftime('%Y-%m-%d %H:%M')}　{d.rounds} 轮")
        L.append("")
        for turn in d.transcript or []:
            L.append(
                f"**第 {turn.get('round', '?')} 轮 · {turn.get('name', '')}（{turn.get('role', '')}）**"
            )
            L.append("")
            L.append(turn.get("content", ""))
            L.append("")
        last = (d.transcript or [{}])[-1].get("content", "") if d.transcript else ""
        if d.conclusion and d.conclusion.strip() != last.strip():
            L.append("**结论**")
            L.append("")
            L.append(d.conclusion)
            L.append("")
    if not debates:
        L.append("_暂无_")
        L.append("")

    # 附录：条数统计
    L.append("## 附录：数据条数")
    L.append("")
    L.append("| 数据表 | 说明 | 条数 |")
    L.append("| --- | --- | --- |")
    for name, _model, label in TABLES:
        L.append(f"| `{name}` | {label} | {counts.get(name, 0)} |")
    L.append("")
    L.append("---")
    L.append("")
    L.append("由 LifeOS 自动生成。JSON 备份包含全部字段，可完整还原；Markdown 归档用于长期阅读与迁移。")

    stamp = now.strftime("%Y%m%d-%H%M")
    return Response(
        content="\n".join(L).encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="lifeos-archive-{stamp}.md"'
        },
    )
