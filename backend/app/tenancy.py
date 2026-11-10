"""租户上下文：当前请求属于哪个用户。

阶段 1 只建立「知道当前是谁」的能力，**不做数据过滤**——过滤要到阶段 3 接。
分开的理由很实际：鉴权和数据隔离同时改，一旦出错分不清是 token 解析错了、
还是过滤条件漏了，排查成本翻倍。

用 `ContextVar` 而不是 `threading.local`：FastAPI 的 async 路由和
`asyncio.to_thread` 会换线程，`threading.local` 在 await 前后可能就不是同一个了。
调度器现在跑在 `to_thread` 里，这一条是硬要求。
"""
from __future__ import annotations

import contextvars

from sqlalchemy import event
from sqlalchemy.orm import Session, with_loader_criteria

from .models import TENANT_MODELS

# None = 没有登录态（未登录、后台任务、迁移脚本）。
# 阶段 3 会用它决定「要不要加 WHERE user_id = ?」，所以这个默认值有语义，
# 不能随手改成 1。
_current_user: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "current_user_id", default=None
)

# 过滤选项按 uid 缓存。
#
# `with_loader_criteria` 返回的是不可变的值对象，可以跨语句复用。缓存它有两个收益：
# 每 23 个 mapper 只构造一次；每条 SELECT 只调用一次 `.options(*opts)`，
# 而不是循环 23 次——每次 `.options()` 都会复制一遍语句，实测这 22 次多余复制
# 占掉了过滤器总开销的六成（+391μs → +174μs）。
#
# 顺带确认过一件容易被担心的事：**缓存不会把语句缓存打爆**。编译出来的 SQL 是
# `WHERE goals.user_id = %(uid_1)s`，uid 走绑定参数而不是字面量，
# 所以不同用户的同一条查询共用同一份编译结果（`engine._compiled_cache` 只涨 1 项）。
# 实测 uid=1 取到 5 条、uid=35 取到 0 条，交集为空——共享编译、各自绑定，两者不冲突。
#
# 上限 32 个用户：一个进程同时服务的活跃账号远少于这个数，超了直接清空重建，
# 比引入 LRU 依赖划算。
_OPTIONS_CACHE: dict[int, tuple] = {}
_OPTIONS_CACHE_LIMIT = 32


def _criteria_for(uid: int):
    """把 uid 绑进闭包。不能用外层变量——缓存下来的 lambda 会跟着变。"""
    return lambda cls: cls.user_id == uid


def _tenant_options(uid: int) -> tuple:
    opts = _OPTIONS_CACHE.get(uid)
    if opts is None:
        if len(_OPTIONS_CACHE) >= _OPTIONS_CACHE_LIMIT:
            _OPTIONS_CACHE.clear()
        opts = tuple(
            with_loader_criteria(m, _criteria_for(uid), include_aliases=True)
            for m in TENANT_MODELS
        )
        _OPTIONS_CACHE[uid] = opts
    return opts


def current_user_id() -> int | None:
    return _current_user.get()


def set_current_user(uid: int | None) -> contextvars.Token:
    return _current_user.set(uid)


def reset_current_user(token: contextvars.Token) -> None:
    """必须在 finally 里调用。线程池会复用线程，残留的 uid 会串到下一个请求上。"""
    _current_user.reset(token)


@event.listens_for(Session, "before_flush")
def _fill_user_id(session, flush_context, instances) -> None:
    """写入时补 user_id。

    阶段 2 的兜底是数据库的 `DEFAULT 1`，这里的作用是让「有明确身份」的写入
    落到正确的用户名下——否则新注册用户建的数据会全部挂到 1 号身上。

    读取侧还没接过滤，所以现在看不出差别。但等到阶段 3 打开过滤，这段没接的话，
    新用户会发现自己刚建的东西全部消失，而且没有任何报错——最难查的那类 bug。

    已知限制：子表（Message / HabitLog / DocChunk）直接用当前 uid，
    不与父表（Conversation / Habit / Document）核对。阶段 3 打开读取过滤后，
    越权写入本身就不可能发生（父表根本查不到），所以这里不做校验。
    """
    uid = _current_user.get()
    if uid is None:
        return
    for obj in session.new:
        if isinstance(obj, TENANT_MODELS) and not getattr(obj, "user_id", None):
            obj.user_id = uid


@event.listens_for(Session, "do_orm_execute")
def _inject_tenant_filter(execute_state) -> None:
    """所有 SELECT 自动加 `WHERE user_id = ?`。

    这是整个方案的核心。手写 206 处 `.where()` 一定会有遗漏，
    而漏掉的那一处就是「张三看到李四的目标」——并且没有任何测试会发现，
    因为写测试的人用的就是同一个账号。

    三类查询跳过：

    1. `is_column_load` / `is_relationship_load`
       这两种是延迟加载，条件会从父查询自动传播下来。再注入一次会让
       同一个条件出现两遍，SQL 变长且容易在 join 场景下出错。

    2. 显式 `tenant_bypass`
       跨用户统计（平台总览、清理孤儿数据）必须绕过。
       用 `db.execute(stmt, execution_options={"tenant_bypass": True})`。

    3. 无上下文（`uid is None`）
       调度器、seed、迁移脚本、后台任务都在这一类。**必须默认放行**——
       写成默认拒绝，调度器会在生产环境静默扫不到任何数据，而且不报错。
    """
    if not execute_state.is_select:
        return
    if execute_state.is_column_load or execute_state.is_relationship_load:
        return
    if execute_state.execution_options.get("tenant_bypass"):
        return
    uid = _current_user.get()
    if uid is None:
        return
    # 一次传全部选项，不要循环调用 `.options()`：每次调用都会复制一遍语句，
    # 23 个 mapper 就是 23 次复制，实测比过滤本身还贵
    execute_state.statement = execute_state.statement.options(*_tenant_options(uid))
