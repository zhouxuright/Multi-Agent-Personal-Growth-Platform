# 多租户改造实施方案

> 目标：把「单用户本地 Demo」改造成「多用户可对外服务」。
> 这是商业化的第一道门槛——没有它，产品只能自己用。
>
> **进度：阶段 1–5 全部完成（2026-11-10）。多租户改造收尾。**
>
> 阶段 1：`users` 加账号字段、`app/auth.py`（scrypt + HMAC 令牌）、
> `app/tenancy.py`（ContextVar）、`app/deps.py`、`/api/auth/*` 六个接口、中间件解析。
>
> 阶段 2：23 张业务表继承 `TenantMixin` 加 `user_id`（`NOT NULL DEFAULT 1` + 索引）、
> `TENANT_MODELS` 集中登记、`before_flush` 写入自动归属、
> `uq_habit_day` 重建为含 `user_id` 的三列、存量 3878 行全部归位。
>
> 阶段 3：`do_orm_execute` + `with_loader_criteria` 自动注入 `WHERE user_id = ?`、
> RAG 索引缓存按用户分桶、`tenant_bypass` 逃生门、越权读返回 404。
>
> 阶段 4：调度器改成按 `status='active'` 的用户逐个跑（每人一个 session、
> `finally` 里 reset 身份、单用户异常不中断整轮）、注册只灌 6 条内置规则不灌 demo、
> 备份导出剔除 `password_hash` 且 `users` 表单独按 id 过滤、
> 注销走软删除（旧令牌 401 / 再登录 403 / 数据保留）、
> 补 `backend/scripts/purge_orphans.py`（dry-run 优先）兜住硬删留下的孤儿行。
>
> 阶段 5：登录 / 注册界面与强制鉴权开关（`AUTH_REQUIRED`）、401 广播回登录页、
> 备份下载改走带令牌的 blob、`agents.total_runs` 按用户现算、
> 注入优化（23 次 `.options()` → 1 次，+391μs → +174μs）、
> `backend/scripts/load_test.py` 压测。
>
> `verify_p20.py` 28/28、`verify_p21.py` 19/19、`verify_p22.py` 28/28、`verify_p23.py` 25/25、
> `verify_p24.py` 24/24（登录门禁与全站计数器）。
> 冒烟 207/207、契约 157 操作 / 139 调用点 / 幽灵 0、幻觉 0、`ruff` / `tsc` / `build` 全过。
> 压测：看板 p50 222ms / QPS 35，过滤器摊到请求 1.7%。

---

## 一、现状盘点（真实数字）

| 项 | 现状 | 影响 |
|---|---|---|
| 数据表 | 25 张 | 23 张需要加 `user_id`（`users` / `agents` 除外） |
| 已有 `user_id` | **0 个** | 全部数据无归属，所有用户共享一份 |
| 当前用户来源 | `db.get(User, 1)` 硬编码 | 永远只有一个人 |
| 查询点 | 206 处 `select()`，分布在 28 个路由模块 + 20 个 Agent 模块 | 手改必漏 |
| 鉴权 | 无 | 没有登录、没有 token、没有密码 |
| 数据库账号 | `root` / 明文密码写死在 `config.py` | 生产环境直接裸奔 |
| ORM 版本 | SQLAlchemy 2.1.6 | 支持 `with_loader_criteria`，方案可行 |

**结论**：不是「加个字段」的事。这是一次贯穿数据层、请求层、后台任务的横切改造。

---

## 二、核心设计决策

### 三种做法对比

| 方案 | 做法 | 评价 |
|---|---|---|
| A. 逐处手改 | 在 206 处查询上手写 `.where(X.user_id == uid)` | ❌ 一定漏。漏一处就是数据泄露，且无法静态检查 |
| **B. 全局拦截器** | 在 `do_orm_execute` 事件里统一注入过滤条件 | ✅ **选它**。一处配置全覆盖，新增代码自动受保护 |
| C. 分库分表 | 每个用户一个 schema | ❌ 运维成本爆炸，当前规模完全不需要 |

**选 B 的理由**：数据隔离必须是「默认安全」。方案 A 是「默认不安全 + 靠人记得」，随着代码增长必然失守。方案 B 是「默认安全 + 显式放行」，漏不掉。

### 已验证

`scripts/poc_tenancy.py` 用独立 SQLite 复现了整套机制，**6 项全过**：

```
PASS  无上下文时能看到全部（调度器不被误拦）  2 条
PASS  写入时自动填充 user_id  [1]
PASS  读取时自动过滤（只看到自己的）  ['A 的目标']
PASS  关联表同样被过滤  1 条
PASS  按 id 直查别人的数据也读不到  0 条
PASS  db.get 同样受隔离保护
```

---

## 三、核心机制（接入用这份代码）

新建 `backend/app/tenancy.py`：

```python
"""多租户隔离：读写双向自动加 user_id。"""
import contextvars
from sqlalchemy import event
from sqlalchemy.orm import Session, with_loader_criteria

# 用 ContextVar 而不是 threading.local：async 路由和 asyncio.to_thread
# 会换线程，threading.local 在 await 前后可能不是同一个。调度器跑在 to_thread 里。
_current_user: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "current_user_id", default=None
)

def set_current_user(uid: int | None):
    return _current_user.set(uid)

def reset_current_user(token) -> None:
    _current_user.reset(token)

@event.listens_for(Session, "do_orm_execute")
def _inject_tenant_filter(execute_state) -> None:
    if not execute_state.is_select:
        return
    uid = _current_user.get()
    if uid is None:
        return  # 后台任务/迁移/评测夹具：显式放行
    for mapper in TENANT_MODELS:
        execute_state.statement = execute_state.statement.options(
            with_loader_criteria(mapper, lambda cls: cls.user_id == uid, include_aliases=True)
        )

@event.listens_for(Session, "before_flush")
def _fill_user_id(session, flush_context, instances) -> None:
    uid = _current_user.get()
    if uid is None:
        return
    for obj in session.new:
        if isinstance(obj, TENANT_MODELS) and getattr(obj, "user_id", None) is None:
            obj.user_id = uid
```

`TENANT_MODELS` 是 23 个模型类的元组，集中定义一处。

---

## 四、数据模型改造

### 表分类

| 类型 | 表 | 处理 |
|---|---|---|
| 全局（不加） | `users` `agents` | Agent 是平台花名册，全用户共享 |
| 直接归属 | `goals` `tasks` `habits` `journals` `conversations` `documents` `memories` `insights` `notifications` `automations` `triggers` `decisions` `plans` `reflections` `debates` `events` `agent_runs` `time_blocks` | 加 `user_id`，建索引 |
| 间接归属 | `habit_logs` `messages` `doc_chunks` `rag_eval_cases` `interview_gaps` | **也加** `user_id`（冗余但安全） |

**为什么子表也要加**：靠 `join` 父表过滤，一旦某处漏了 join 就泄露。冗余一列换「不会错」，值。代价是要在 `before_flush` 里校验子表 `user_id` 与父表一致。

### 唯一约束要改

现有唯一约束在多用户下会跨用户冲突，必须加 `user_id`：

```python
# 改前
UniqueConstraint("habit_id", "checkin_date", name="uq_habit_day")
# 改后
UniqueConstraint("user_id", "habit_id", "checkin_date", name="uq_habit_day")
```

同理检查 `habits.name`、`goals.title`、`agents.code`（这个是全局的，不用改）。

### User 表扩展

现在是「资料卡」，要变成「账号」：

```python
email: Mapped[str | None] = mapped_column(String(128), unique=True, nullable=True, index=True)
password_hash: Mapped[str] = mapped_column(String(255), default="")
status: Mapped[str] = mapped_column(String(16), default="active")  # active / disabled
last_login: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
```

密码用 `argon2-cffi`（纯 Python 可装，无编译依赖，符合零重依赖原则）。

---

## 五、五个阶段

| 阶段 | 内容 | 产出 | 状态 |
|---|---|---|---|
| **1. 地基** | `User` 扩字段、`tenancy.py`、`get_current_user` 依赖、登录/注册/刷新接口 | 能拿到 `uid` | ✅ 完成（p20 28/28） |
| **2. 模型** | 23 张表加 `user_id`、改唯一约束、写数据迁移（存量归 `user_id=1`） | 表结构就绪 | ✅ 完成（p21 19/19） |
| **3. 接入** | 注册 `TENANT_MODELS`、逐路由审查、`get_user()` 改为按 uid 取 | 读写自动隔离 | ✅ 完成（p22 28/28） |
| **4. 边界** | 调度器按用户循环、`seed` 按用户初始化、备份/导出按用户、注销软删除 | 无泄露死角 | ✅ 完成（p23 25/25） |
| **5. 验证** | 跨租户越权测试、全量回归、压测、登录界面 | 可交付 | ✅ 完成（p24 24/24 + 压测） |

**合计 19–28 个工作日**，单人全职 4 周左右。

### 各阶段验收标准

| 阶段 | 验收 |
|---|---|
| 1 | 注册 → 登录 → 拿 token → `/users/me` 返回正确的人 |
| 2 | 迁移脚本可重复执行（幂等）；存量数据全部归到 1 号用户 |
| 3 | 新建 2 个用户，各自建目标，互不可见（含 `db.get` 直查） |
| 4 | 调度器能扫全量；新用户注册后自动获得初始数据；导出只含自己 |
| 5 | 越权测试 0 泄露；207 项冒烟全 200；`verify_p*` 全过 |

---

## 六、坑清单（这部分最值钱）

| # | 坑 | 后果 | 对策 |
|---|---|---|---|
| 1 | `db.get()` 命中 identity map 时不发查询，**不过滤** | 同一 session 内读到别人的数据 | 禁止直接用 `db.get`，封装 `get_own()` |
| 2 | `with_loader_criteria` 的 lambda 破坏语句缓存 | 高并发下 SQL 解析开销上升 | 压测确认；必要时按 uid 分桶缓存 |
| 3 | 调度器无上下文 → 默认放行 | 若写成「默认拒绝」，生产环境静默扫不到数据 | 放行 + 日志记录 bypass 次数 |
| 4 | `seed.py` 只给 `id=1` 灌数据 | 新用户进来 5 个 Agent 全空壳，次日留存归零 | 注册时同步 seed |
| 5 | RAG 检索未按用户过滤 | **A 的私人文档被 B 检索出来**，最严重的泄露 | `doc_chunks` 加 `user_id`，检索入口强制带 |
| 6 | `llm.py` 的 `threading.local` 用量累加 | 多用户成本串账 | 改为 `ContextVar`，按 uid 记账 |
| 7 | 备份/导出接口导全库 | 用户 A 下载到全站数据 | 强制按 uid 过滤，并加审计日志 |
| 8 | 唯一约束未加 `user_id` | 用户 B 打卡报「重复」，因为 A 打过 | 见第四节 |
| 9 | 存量数据归属 | 迁移后数据消失 | 统一 `UPDATE ... SET user_id = 1`，先备份 |
| 10 | **删用户不级联** | 阶段 2 实测撞到：删掉测试用户后，`events` 里留下 2 条 `user_id=8` 的孤儿行。阶段 3 打开过滤后，这些数据谁都看不见，却一直占空间 | 注销走软删除（`status='deleted'`），或级联清理 + 定期扫孤儿 |
| 11 | `server_default="1"` 的副作用 | 新库忘加 `before_flush` 时，所有写入静默落 1 号，不报错 | 靠 `verify_p21` 的 D1/D3 断言兜住：带令牌写入必须落到该用户名下 |

---

## 七、不做什么（避免范围失控）

- ❌ 不做组织/团队多层级（当前是个人产品）
- ❌ 不做行级权限矩阵（只有「本人」一种权限）
- ❌ 不做分库分表（单库支撑到万级用户足够）
- ❌ 不改现有 URL 结构（`user_id` 从 token 取，不进 path，避免越权改 URL）

---

## 八、下一步

改造本身已经收尾（阶段 1–4 全部落地，阶段 5 的回归与压测也过了）。
接下来要做的不再是「让第二个用户能用」，而是**上线前剩下的两件事**：

1. **打开 `AUTH_REQUIRED`**：开关和前端登录页都已就绪（见 README 第二十七章），
   现在只差在 `.env` 里取消一行注释。建议先在预发环境开一周，观察有没有
   漏网的匿名请求
2. **邮件验证 / 找回密码**：注册目前不验证邮箱真实性，账号丢了找不回。
   这一步需要发信通道（SMTP 或第三方），是唯一还没做的「账号必备功能」

### 已完成的两项（原计划里的）

- **压测**：`backend/scripts/load_test.py`。实测看板接口 p50 222ms / QPS 35，
  过滤器单次 +185μs、摊到一次请求 3.7ms（1.7%），可以忽略。
  顺手把注入从「循环 23 次 `.options()`」改成「一次传 23 个选项」，
  +391μs → +174μs
- **登录界面**：`pages/Login.tsx` + `App.tsx` 门禁 + 侧栏账号区。
  强制模式下未登录停在登录页，401 会广播回登录页

### 仍未根治的

- 坑清单第 1 条（`db.get` 命中 identity map 不过滤）——靠「同一 session 内只处理
  一个用户」的约定规避。将来出现同一请求里跨用户读写的场景，要补 `get_own()` 封装
- `agents.total_runs` 已改成按用户现算（一次 `GROUP BY`），但**写入侧的累加还在**
  （`orchestrator.py` / `conversation.py` 仍然 `agent.total_runs += 1`）。
  那个列现在是死数据，等确认没人读之后再删
