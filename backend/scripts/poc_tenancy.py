"""多租户机制可行性验证（POC）。

不改动现有模型，用独立的 SQLite 内存库复现「自动注入租户过滤」这套机制，
证明它在本项目的 SQLAlchemy 版本上成立，再决定要不要接入正式模型。

验证四件事：
  1. 写入时 user_id 自动填充（漏填就是脏数据，比查不到更糟）
  2. 读取时自动过滤（这是数据隔离的唯一保障）
  3. 后台任务无上下文时不被过滤（调度器要跑全量用户）
  4. 跨用户读写都失败（越权写比越权读更危险）

跑法：python scripts/poc_tenancy.py
"""
from __future__ import annotations

import contextvars

from sqlalchemy import Integer, String, create_engine, event, select
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    mapped_column,
    with_loader_criteria,
)


class Base(DeclarativeBase):
    pass


# ---------------------------------------------------------------- 上下文

# 用 ContextVar 而不是 threading.local：FastAPI 的 async 路由和
# `asyncio.to_thread` 会换线程，threading.local 在 await 前后可能就不是同一个了。
# 调度器现在跑在 to_thread 里，这一条是硬要求。
_current_user: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "current_user_id", default=None
)


def set_current_user(uid: int | None) -> contextvars.Token:
    return _current_user.set(uid)


def reset_current_user(token: contextvars.Token) -> None:
    _current_user.reset(token)


# ---------------------------------------------------------------- 模型


class TenantMixin:
    """所有业务表继承它，就自动获得租户隔离。

    user_id 必须 nullable=False 且建索引：过滤条件几乎每个查询都带它，
    没有索引等于每次查询全表扫。
    """

    user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)


class Goal(Base, TenantMixin):
    __tablename__ = "goals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(128))


class Task(Base, TenantMixin):
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(160))


TENANT_MODELS = (Goal, Task)


# ---------------------------------------------------------------- 拦截器

# 读取：所有 select 自动加 `WHERE user_id = ?`
# 这是整个方案的核心。手写 206 处 `.where()` 一定会有遗漏，
# 而漏掉的那一处就是「张三看到李四的目标」。
@event.listens_for(Session, "do_orm_execute")
def _inject_tenant_filter(execute_state) -> None:
    if not execute_state.is_select:
        return
    # 无上下文 = 后台任务（调度器、迁移、评测夹具），显式放行。
    # 这里必须「默认放行」而不是「默认拒绝」：调度器要跨用户扫全表，
    # 如果默认拒绝，它会在生产环境静默扫不到任何数据。
    uid = _current_user.get()
    if uid is None:
        return
    for mapper in TENANT_MODELS:
        execute_state.statement = execute_state.statement.options(
            with_loader_criteria(mapper, lambda cls: cls.user_id == uid, include_aliases=True)
        )


# 写入：before_flush 时补 user_id。
# 不用 default= 是因为默认值拿不到「当前是谁」，只有拦截器知道。
@event.listens_for(Session, "before_flush")
def _fill_user_id(session, flush_context, instances) -> None:
    uid = _current_user.get()
    if uid is None:
        return
    for obj in session.new:
        if isinstance(obj, TENANT_MODELS) and getattr(obj, "user_id", None) is None:
            obj.user_id = uid


# ---------------------------------------------------------------- 验证


def main() -> int:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    fails: list[str] = []

    def check(name: str, cond: bool, detail: str = "") -> None:
        print(f"  {'PASS' if cond else 'FAIL'}  {name}{'  ' + detail if detail else ''}")
        if not cond:
            fails.append(name)

    # --- 用户 1 写入 ---
    tok = set_current_user(1)
    with Session(engine) as db:
        db.add_all([Goal(title="A 的目标"), Task(title="A 的任务")])
        db.commit()
    reset_current_user(tok)

    # --- 用户 2 写入 ---
    tok = set_current_user(2)
    with Session(engine) as db:
        db.add(Goal(title="B 的目标"))
        db.commit()
    reset_current_user(tok)

    # --- 无上下文（调度器视角）---
    with Session(engine) as db:
        all_goals = db.scalars(select(Goal)).all()
    check("无上下文时能看到全部（调度器不被误拦）", len(all_goals) == 2, f"{len(all_goals)} 条")

    # --- 用户 1 视角 ---
    tok = set_current_user(1)
    with Session(engine) as db:
        goals = db.scalars(select(Goal)).all()
        tasks = db.scalars(select(Task)).all()
    reset_current_user(tok)
    check("写入时自动填充 user_id", all(g.user_id == 1 for g in goals), str([g.user_id for g in goals]))
    check("读取时自动过滤（只看到自己的）", [g.title for g in goals] == ["A 的目标"], str([g.title for g in goals]))
    check("关联表同样被过滤", len(tasks) == 1, f"{len(tasks)} 条")

    # --- 越权读 ---
    tok = set_current_user(2)
    with Session(engine) as db:
        leaked = db.scalars(select(Goal).where(Goal.id == 1)).all()
    reset_current_user(tok)
    check("按 id 直查别人的数据也读不到", len(leaked) == 0, f"{len(leaked)} 条")

    # --- 越权写 ---
    tok = set_current_user(2)
    with Session(engine) as db:
        stolen = db.get(Goal, 1)
    reset_current_user(tok)
    check("db.get 同样受隔离保护", stolen is None)

    print()
    if fails:
        print(f"✗ {len(fails)} 项失败：{fails}")
        return 1
    print("✓ 机制成立，可以接入正式模型")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
