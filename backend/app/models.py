"""SQLAlchemy ORM 模型：LifeOS 全部数据表。"""
from datetime import date, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base


def now() -> datetime:
    return datetime.now()


class TenantMixin:
    """所有业务表的租户列。

    `server_default=text("1")` 是过渡期的安全网。阶段 2 只加列、不接过滤，
    现有代码（以及调度器、seed、迁移脚本这些没有请求上下文的路径）不会主动填
    `user_id`，靠数据库默认值兜底，一行都不会写失败。

    阶段 3 打开过滤后，`before_flush` 会用真实 uid 覆盖它；`server_default`
    则退化成「老数据归属」的标记，不再参与日常写入。

    不用 `nullable=True`：允许为空等于允许「无主数据」，而阶段 3 的过滤条件是
    `WHERE user_id = ?`，空值永远匹配不上——那些行会变成谁都看不见的孤儿。
    """

    user_id: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("1"), index=True
    )


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), default="探索者")
    motto: Mapped[str] = mapped_column(String(255), default="每天进步 1%")
    avatar: Mapped[str] = mapped_column(String(16), default="🧑‍🚀")
    level: Mapped[int] = mapped_column(Integer, default=1)
    xp: Mapped[int] = mapped_column(Integer, default=0)
    # 账号字段。老数据（以及 seed 出来的 1 号用户）这三项为空，
    # 所以 email 必须允许 NULL——否则加唯一索引时存量行会互相冲突。
    email: Mapped[str | None] = mapped_column(
        String(128), unique=True, nullable=True, index=True
    )
    # 存的是 `scrypt$n$r$p$salt$hash`，不是密码本身。
    # 空字符串表示「这个账号还没设密码」，登录时必须直接拒绝。
    password_hash: Mapped[str] = mapped_column(String(255), default="")
    status: Mapped[str] = mapped_column(String(16), default="active", index=True)
    last_login: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Agent(Base):
    """Agent 注册表：平台的"员工花名册"。"""

    __tablename__ = "agents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(64))
    role: Mapped[str] = mapped_column(String(64))
    emoji: Mapped[str] = mapped_column(String(16), default="🤖")
    color: Mapped[str] = mapped_column(String(32), default="#7c5cff")
    description: Mapped[str] = mapped_column(Text, default="")
    system_prompt: Mapped[str] = mapped_column(Text, default="")
    domain: Mapped[str] = mapped_column(String(32), default="mind")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    total_runs: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Goal(TenantMixin, Base):
    __tablename__ = "goals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(128))
    domain: Mapped[str] = mapped_column(String(32), default="knowledge", index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    progress: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), default="active", index=True)
    target_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

    tasks: Mapped[list["Task"]] = relationship(back_populates="goal", cascade="all, delete-orphan")


class Task(TenantMixin, Base):
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    goal_id: Mapped[int | None] = mapped_column(
        ForeignKey("goals.id", ondelete="CASCADE"), nullable=True, index=True
    )
    title: Mapped[str] = mapped_column(String(160))
    notes: Mapped[str] = mapped_column(Text, default="")
    domain: Mapped[str] = mapped_column(String(32), default="efficiency", index=True)
    priority: Mapped[int] = mapped_column(Integer, default=2)  # 1 最高
    status: Mapped[str] = mapped_column(String(16), default="todo", index=True)
    xp_reward: Mapped[int] = mapped_column(Integer, default=20)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

    goal: Mapped[Goal | None] = relationship(back_populates="tasks")


class Habit(TenantMixin, Base):
    __tablename__ = "habits"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(96))
    domain: Mapped[str] = mapped_column(String(32), default="health")
    icon: Mapped[str] = mapped_column(String(16), default="✅")
    frequency: Mapped[str] = mapped_column(String(16), default="daily")
    target_per_week: Mapped[int] = mapped_column(Integer, default=7)
    streak: Mapped[int] = mapped_column(Integer, default=0)
    best_streak: Mapped[int] = mapped_column(Integer, default=0)
    total_checkins: Mapped[int] = mapped_column(Integer, default=0)
    last_checkin: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

    logs: Mapped[list["HabitLog"]] = relationship(back_populates="habit", cascade="all, delete-orphan")


class HabitLog(TenantMixin, Base):
    __tablename__ = "habit_logs"
    # 唯一约束加上 user_id。严格说 `habit_id` 是全局自增，两列已经够用，
    # 这里不是修 bug，是把语义补完整：唯一性本来就该在租户内表达。
    # 将来 habit 改成用户内编号、或按用户分片，这个三列组合不用再改表；
    # 顺带它也是「某用户某习惯某天」的联合索引。
    __table_args__ = (
        UniqueConstraint("user_id", "habit_id", "checkin_date", name="uq_habit_day"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    habit_id: Mapped[int] = mapped_column(ForeignKey("habits.id", ondelete="CASCADE"), index=True)
    checkin_date: Mapped[date] = mapped_column(Date, index=True)
    note: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

    habit: Mapped[Habit] = relationship(back_populates="logs")


class Journal(TenantMixin, Base):
    __tablename__ = "journals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(160), default="")
    content: Mapped[str] = mapped_column(Text)
    mood: Mapped[int] = mapped_column(Integer, default=3)
    energy: Mapped[int] = mapped_column(Integer, default=3)
    tags: Mapped[str] = mapped_column(String(255), default="")
    ai_reply: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class AgentRun(TenantMixin, Base):
    """Agent 执行留痕：可解释性的基础。"""

    __tablename__ = "agent_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    agent_code: Mapped[str] = mapped_column(String(32), index=True)
    trigger_event: Mapped[str] = mapped_column(String(64), default="manual")
    input_summary: Mapped[str] = mapped_column(String(255), default="")
    output_text: Mapped[str] = mapped_column(Text, default="")
    actions: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="success")
    engine: Mapped[str] = mapped_column(String(16), default="rule")
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    # 成本三件套。没有它们，`engine` 字段只能告诉你「用没用模型」，
    # 回答不了「这个月花了多少」「降级了几次」这两个真正要盯的问题。
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    cost_cny: Mapped[float] = mapped_column(Float, default=0.0)
    # 降级 = 尝试过 LLM 但失败了。和「本来就没打算用 LLM」必须分开记，
    # 否则事件触发的规则调用会被算成降级，降级率虚高十倍。
    degraded: Mapped[bool] = mapped_column(Boolean, default=False)
    degrade_reason: Mapped[str] = mapped_column(String(120), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class Memory(TenantMixin, Base):
    """Agent 长期记忆。"""

    __tablename__ = "memories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    agent_code: Mapped[str] = mapped_column(String(32), index=True)
    kind: Mapped[str] = mapped_column(String(24), default="fact")
    content: Mapped[str] = mapped_column(Text)
    importance: Mapped[float] = mapped_column(Float, default=0.5)
    # agent = 只有该 Agent 知道；global = 所有 Agent 共享的硬约束 / 稳定偏好
    scope: Mapped[str] = mapped_column(String(16), default="agent", index=True)
    # active = 参与注入；archived = 已遗忘/被合并；superseded = 被更新的同槽位事实取代
    status: Mapped[str] = mapped_column(String(12), default="active", index=True)
    # 槽位：把「住杭州」「住北京」归到同一个 slot，新的才能覆盖旧的。
    # 空串表示没识别出槽位，走原来的「同内容才合并」逻辑。
    slot: Mapped[str] = mapped_column(String(32), default="", index=True)
    # 被哪条记忆取代。留链而不是删除，才能回答「我什么时候改的口径」
    superseded_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Insight(TenantMixin, Base):
    """复盘官产出的洞察 / 周报。"""

    __tablename__ = "insights"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    agent_code: Mapped[str] = mapped_column(String(32), default="reviewer")
    title: Mapped[str] = mapped_column(String(160))
    content: Mapped[str] = mapped_column(Text)
    period: Mapped[str] = mapped_column(String(32), default="weekly")
    score: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class Event(TenantMixin, Base):
    """领域事件流：Agent 之间协作的"总线"。"""

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    type: Mapped[str] = mapped_column(String(48), index=True)
    source: Mapped[str] = mapped_column(String(32), default="system")
    title: Mapped[str] = mapped_column(String(160))
    payload: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class Conversation(TenantMixin, Base):
    """多轮对话会话：每个 Agent 可以有多条会话线。"""

    __tablename__ = "conversations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    agent_code: Mapped[str] = mapped_column(String(32), index=True)
    title: Mapped[str] = mapped_column(String(120), default="新对话")
    message_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)

    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation", cascade="all, delete-orphan"
    )


class Message(TenantMixin, Base):
    """对话消息：user / assistant 交替。"""

    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[int] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(String(16), default="user")
    content: Mapped[str] = mapped_column(Text)
    engine: Mapped[str] = mapped_column(String(16), default="rule")
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    # 1 = 有用，-1 = 没用，None = 未评价
    feedback: Mapped[int | None] = mapped_column(Integer, nullable=True)
    feedback_note: Mapped[str] = mapped_column(String(255), default="")
    # 这条回答引用了哪些依据（日志 / 目标 / 决策 / 记忆…），回答完就存下来，
    # 隔天回看还能点开当时引用的原文
    citations: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # 回答忠实度：0~1，被引用证据支撑住的断言占比。
    # 存下来才能回答「换了模型/改了提示词之后，编造变多了还是变少了」——
    # 只看对话记录是看不出来的，读起来都挺顺。
    faith_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    # 逐句判定明细，含不支撑的句子和原因，供前端展开核对
    faith_detail: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # 这一轮给过的追问按钮。落库是为了下一轮能避开它们——
    # 不存的话，用户点完第一个追问，下一轮会把同一份菜单原样还给他，
    # 只少掉刚点的那条，点两次就腻了。
    followups: Mapped[list | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)

    conversation: Mapped[Conversation] = relationship(back_populates="messages")


class Notification(TenantMixin, Base):
    """站内通知：Agent 主动推送的消息。"""

    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    type: Mapped[str] = mapped_column(String(32), index=True)
    title: Mapped[str] = mapped_column(String(160))
    content: Mapped[str] = mapped_column(Text, default="")
    agent_code: Mapped[str] = mapped_column(String(32), default="")
    level: Mapped[str] = mapped_column(String(16), default="info")
    read: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    payload: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class Debate(TenantMixin, Base):
    """Agent 圆桌：多 Agent 就同一议题轮转发言。"""

    __tablename__ = "debates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    topic: Mapped[str] = mapped_column(String(160))
    participants: Mapped[list | None] = mapped_column(JSON, nullable=True)
    transcript: Mapped[list | None] = mapped_column(JSON, nullable=True)
    conclusion: Mapped[str] = mapped_column(Text, default="")
    rounds: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class Automation(TenantMixin, Base):
    """用户自定义的自动化规则：到点让某个 Agent 自己干活。

    内置的只有早报 / 习惯提醒 / 周报三条，写死在代码里。
    这张表让用户用一句话就能加规则：「每周日晚上 8 点帮我复盘这周」。
    """

    __tablename__ = "automations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(80))
    agent_code: Mapped[str] = mapped_column(String(32), index=True)
    prompt: Mapped[str] = mapped_column(String(500), default="")
    # daily / workday / weekly / monthly
    freq: Mapped[str] = mapped_column(String(12), default="daily")
    weekday: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 0=周一
    day_of_month: Mapped[int | None] = mapped_column(Integer, nullable=True)
    hour: Mapped[int] = mapped_column(Integer, default=9)
    minute: Mapped[int] = mapped_column(Integer, default=0)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_status: Mapped[str] = mapped_column(String(16), default="")
    last_output: Mapped[str] = mapped_column(Text, default="")
    run_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class Trigger(TenantMixin, Base):
    """条件触发规则：指标满足条件才推送，而不是每天固定时间推。

    内置的三条主动推送（早报 / 习惯提醒 / 周报）都是「到点就说话」，
    说不出「你已经连续 4 天没运动了」这种话——因为时间点跟状态无关。
    这张表把「什么时候说」从时钟换成指标：指标过线才开口，没过线就闭嘴。
    """

    __tablename__ = "triggers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(80))
    # habit_gap / overdue_tasks / goal_stalled / mood_low / energy_low
    # no_journal / done_rate / streak_broken
    metric: Mapped[str] = mapped_column(String(32), index=True)
    op: Mapped[str] = mapped_column(String(4), default=">=")  # >= <= ==
    threshold: Mapped[float] = mapped_column(Float, default=3)
    window_days: Mapped[int] = mapped_column(Integer, default=7)
    # habit_gap 用：限定某个习惯（模糊匹配名字），留空则取全部习惯里最差的那个
    target: Mapped[str] = mapped_column(String(64), default="")
    # 组合条件：[{metric, op, threshold, window_days, target}]
    # 为空则退回上面那组单指标字段。为什么保留两套而不是全改成数组：
    # 单条件是最常用的场景，存成一行字段比存成只有一个元素的数组更好读，
    # 老数据也不用迁移。
    conditions: Mapped[list | None] = mapped_column(JSON, nullable=True)
    logic: Mapped[str] = mapped_column(String(8), default="and")  # and / or
    agent_code: Mapped[str] = mapped_column(String(32), default="guardian", index=True)
    level: Mapped[str] = mapped_column(String(16), default="warn")
    cooldown_hours: Mapped[int] = mapped_column(Integer, default=24)
    hint: Mapped[str] = mapped_column(String(300), default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    builtin: Mapped[bool] = mapped_column(Boolean, default=False)
    last_fired_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    fire_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class Decision(TenantMixin, Base):
    """决策日志：每次「为什么这么排」的依据留档。

    系统里有一堆自动决策（今天先做哪个、目标怎么拆、会诊听谁的、什么时候插话），
    过去只有结论没有依据，事后想复盘「那次排得对不对」无从下手。
    这张表把输入、依据、置信度、引擎一起存下来，再让用户事后标记采纳与否，
    于是「这个 Agent 的判断靠不靠谱」从感觉变成可统计的数字。
    """

    __tablename__ = "decisions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(16), index=True)  # sort/decompose/consult/intervene/plan
    title: Mapped[str] = mapped_column(String(200))
    rationale: Mapped[list | None] = mapped_column(JSON, nullable=True)  # ["任务 A 逾期 3 天", ...]
    inputs: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    confidence: Mapped[float] = mapped_column(Float, default=0.6)
    engine: Mapped[str] = mapped_column(String(12), default="rule")  # rule / llm
    agent_code: Mapped[str] = mapped_column(String(32), default="", index=True)
    ref_type: Mapped[str] = mapped_column(String(24), default="")
    ref_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # pending / accepted / rejected / ignored
    outcome: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    outcome_note: Mapped[str] = mapped_column(String(255), default="")
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 事后回看：隔一段时间再问「当初那个判断，现在看对吗」。
    # 当下采纳与否（outcome）和判断质量（verdict）是两件事：
    # 用户可能采纳了一个后来证明错的建议，也可能否决了一个其实对的建议。
    review_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    verdict: Mapped[str] = mapped_column(String(12), default="")  # right / wrong / mixed
    verdict_note: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class Plan(TenantMixin, Base):
    """待确认的执行计划：Agent 先把多步操作列出来，用户点了才真动数据。

    为什么不直接执行：一条消息里改 5 个任务，模型只要有一步理解偏了，
    用户就得挨个撤销。先看计划再执行，把「不可逆风险」挡在动手之前。
    """

    __tablename__ = "plans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    agent_code: Mapped[str] = mapped_column(String(32), index=True)
    title: Mapped[str] = mapped_column(String(120), default="")
    summary: Mapped[str] = mapped_column(String(400), default="")
    # [{tool, args, desc, ok, result}]
    steps: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # pending / executed / cancelled / partial
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    conversation_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    executed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class TimeBlock(TenantMixin, Base):
    """一天里的一个时间段。

    为什么单独建表而不是给 Task 加两个时间字段：
    时间块里不只有任务——「午休」「通勤」「留白」也要占位置，
    否则自动排程会把任务塞进吃饭的时间。这些块没有对应任务，
    用 task_id 可空来表达，比造一堆假任务干净。

    也不存「日期 + 开始时刻」两个字段，直接存 start_at / end_at：
    跨零点的块（23:30-00:30）用两个字段表达会立刻出错。
    """

    __tablename__ = "time_blocks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[int | None] = mapped_column(
        ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True, index=True
    )
    title: Mapped[str] = mapped_column(String(120))
    start_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    end_at: Mapped[datetime] = mapped_column(DateTime)
    # work / break / personal / routine
    kind: Mapped[str] = mapped_column(String(16), default="work")
    note: Mapped[str] = mapped_column(String(255), default="")
    # planned / done / skipped
    status: Mapped[str] = mapped_column(String(16), default="planned", index=True)
    # manual / auto —— 自动排出来的块用户可以一次性全删，手动排的不会被误删
    source: Mapped[str] = mapped_column(String(12), default="manual")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Reflection(TenantMixin, Base):
    """Agent 的自我反思：从自己的历史执行里提炼经验，下一轮生效。

    为什么单独一张表而不是塞进 memory：
    记忆是「关于用户的事实」，反思是「关于我自己该怎么干活」，两者作用域、生命周期、
    失效方式都不同。混在一起的话，用户清理记忆噪声时会把 Agent 的经验一起清掉。

    版本化是为了可回滚：经验是 Agent 自己写的，写歪了必须能退回上一版，
    否则它会带着一条错误经验一直跑下去，而且越跑越自信。
    """

    __tablename__ = "reflections"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    agent_code: Mapped[str] = mapped_column(String(32), index=True)
    # 本次反思覆盖的时间窗口（天）与样本量，样本太少时结论不可信，要标出来
    window_days: Mapped[int] = mapped_column(Integer, default=14)
    sample_size: Mapped[int] = mapped_column(Integer, default=0)
    # 数据面：成功率 / 工具失败率 / 差评率 / 判断准确率，原样存，便于对比版本效果
    metrics: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # 发现的问题（规则判定，可解释，不依赖 LLM）
    findings: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # 提炼出的经验，每条 {text, evidence, kind}
    lessons: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # 同一 Agent 递增；active = 正在生效，superseded = 被新版本替代，rolled_back = 人工回滚
    version: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(16), default="active", index=True)
    engine: Mapped[str] = mapped_column(String(16), default="rule")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class Document(TenantMixin, Base):
    """知识库文档：RAG 的原始素材。

    和 journal 的区别：日志是「我今天的感受」，天然短、天然按天切；
    文档是「我要长期查阅的资料」（笔记、规范、复盘长文、外部资料），
    长到必须先分块才能检索。混在日志表里会让两边的检索逻辑互相将就。
    """

    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(160), index=True)
    # 原文。分块不破坏原文，char_start/char_end 才能指回这里
    content: Mapped[str] = mapped_column(Text)
    # manual=手写 / paste=粘贴 / upload=上传文件 / import=从其它表导入
    source: Mapped[str] = mapped_column(String(16), default="manual")
    doc_type: Mapped[str] = mapped_column(String(24), default="note", index=True)
    tags: Mapped[str] = mapped_column(String(255), default="")
    char_count: Mapped[int] = mapped_column(Integer, default=0)
    chunk_count: Mapped[int] = mapped_column(Integer, default=0)
    # 内容指纹：同内容重复导入直接拦掉，避免知识库里三份一样的文档
    content_hash: Mapped[str] = mapped_column(String(40), default="", index=True)
    status: Mapped[str] = mapped_column(String(12), default="active", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)

    chunks: Mapped[list["DocChunk"]] = relationship(
        back_populates="document", cascade="all, delete-orphan", order_by="DocChunk.ordinal"
    )


class DocChunk(TenantMixin, Base):
    """文档块：检索的最小单元。

    `tokens` 和 `embedding` 是冗余存储，故意冗余：
    - 每次检索都重新分词 + 重新算向量，等于把 O(语料) 的活儿放到每次查询里；
    - 存下来之后，索引只需要读一次，之后全靠进程内缓存。
    代价是导入时要多写一次库，换来的是查询稳定在几十毫秒。
    """

    __tablename__ = "doc_chunks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    document_id: Mapped[int] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True
    )
    ordinal: Mapped[int] = mapped_column(Integer, default=0)
    text: Mapped[str] = mapped_column(Text)
    # 所属标题路径（"总览 > 数据流"），前端显示出处用
    heading: Mapped[str] = mapped_column(String(255), default="")
    char_start: Mapped[int] = mapped_column(Integer, default=0)
    char_end: Mapped[int] = mapped_column(Integer, default=0)
    tokens: Mapped[list | None] = mapped_column(JSON, nullable=True)
    embedding: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # 向量元信息。换 provider / 模型 / 维度后旧向量不可比，必须能识别出来
    vec_provider: Mapped[str] = mapped_column(String(16), default="")
    vec_model: Mapped[str] = mapped_column(String(64), default="")
    vec_dim: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

    document: Mapped[Document] = relationship(back_populates="chunks")


class RagEvalCase(TenantMixin, Base):
    """检索评测集：一条「问题 → 应该命中的文档」。

    RAG 最容易自欺的地方是「看起来答得不错」。调了分块大小、换了融合权重、
    加了重排，到底变好还是变差？没有固定评测集就只能靠感觉，
    而感觉永远会告诉你「这次好像更好了」。
    """

    __tablename__ = "rag_eval_cases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    query: Mapped[str] = mapped_column(String(255))
    # 期望命中的 document id 列表，按重要性排序（第一个最该被召回）
    expect_ids: Mapped[list | None] = mapped_column(JSON, nullable=True)
    note: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class InterviewGap(TenantMixin, Base):
    """主动访谈的问题：一个数据缺口 = 一个可点选的问题。

    和 `notifications` 的区别是「主动」和「有用」的区别：
    通知是告诉你有问题，点掉就消失了，缺口还在；
    访谈的每个选项都绑着一个真实写入动作，点完这件事就闭环了。

    选项只存展示用的 key / label / hint，**动作映射写在代码里**（`interview._apply`）。
    不把可执行 payload 存进库，是因为那等于让数据库能驱动写操作——
    一条被改过的行就能绕过所有业务校验。
    """

    __tablename__ = "interview_gaps"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    # 去重键：同一个主体的同类缺口只问一次（"habit:3" / "goal:7"）
    subject: Mapped[str] = mapped_column(String(64), default="", index=True)
    severity: Mapped[int] = mapped_column(Integer, default=2, index=True)
    title: Mapped[str] = mapped_column(String(120), default="")
    question: Mapped[str] = mapped_column(String(255))
    # 凭什么问这个。没有证据的问题就是打扰
    why: Mapped[str] = mapped_column(String(255), default="")
    choices: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # 哪个 Agent 在问，前端显示头像用
    agent_code: Mapped[str] = mapped_column(String(32), default="reviewer")
    # pending / answered / dismissed / expired
    status: Mapped[str] = mapped_column(String(12), default="pending", index=True)
    answer_key: Mapped[str] = mapped_column(String(32), default="")
    result: Mapped[str] = mapped_column(String(255), default="")
    # 点了「先放着」之后，这个缺口在此时刻之前不再生成
    snooze_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    answered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


# 有租户列的全部模型，集中一处。阶段 3 的拦截器要遍历这个元组注入过滤条件，
# 漏一个表就等于给那张表开了个后门——所以这里**不按需增删**，只和继承
# `TenantMixin` 的类保持一致。`test_tenant_models_complete()` 会校验两者是否对得上。
TENANT_MODELS: tuple[type, ...] = (
    Goal,
    Task,
    Habit,
    HabitLog,
    Journal,
    AgentRun,
    Memory,
    Insight,
    Event,
    Conversation,
    Message,
    Notification,
    Debate,
    Automation,
    Trigger,
    Decision,
    Plan,
    TimeBlock,
    Reflection,
    Document,
    DocChunk,
    RagEvalCase,
    InterviewGap,
)
