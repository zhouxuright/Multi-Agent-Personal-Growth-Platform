"""Pydantic v2 请求/响应模型。统一信封：{success, code, message, data}。"""
import re
from datetime import date, datetime
from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator

T = TypeVar("T")

# 不引 `email-validator` 只为校验一个字符串：多一个依赖，就多一处
# 需要跟着升级的安全面。这个正则覆盖日常邮箱，够用。
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,63}\.[^@\s]{2,}$")


class Envelope(BaseModel, Generic[T]):
    success: bool = True
    code: int = 200
    message: str = "ok"
    data: T | None = None


class ORMBase(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---------------- User ----------------
class UserOut(ORMBase):
    id: int
    name: str
    motto: str
    avatar: str
    level: int
    xp: int
    # 老数据（seed 出来的 1 号用户）没有邮箱，所以这里必须可空
    email: str | None = None


class UserUpdate(BaseModel):
    name: str | None = None
    motto: str | None = None
    avatar: str | None = None


class RegisterIn(BaseModel):
    email: str = Field(min_length=5, max_length=128)
    # 下限 8 位。上限 128 是 scrypt 的实用边界——再长只是白烧 CPU，
    # 密码强度靠长度上限换不来，靠哈希成本
    password: str = Field(min_length=8, max_length=128)
    name: str = Field(default="", max_length=64)

    @field_validator("email")
    @classmethod
    def _norm_email(cls, v: str) -> str:
        # 统一小写：不然 `A@x.com` 和 `a@x.com` 会注册出两个账号，
        # 而用户以为是同一个
        v = v.strip().lower()
        if not EMAIL_RE.match(v):
            raise ValueError("邮箱格式不正确")
        return v


class LoginIn(BaseModel):
    email: str = Field(min_length=5, max_length=128)
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def _norm_email(cls, v: str) -> str:
        return v.strip().lower()


class TokenOut(ORMBase):
    token: str
    expires_at: int
    user: UserOut


# ---------------- Agent ----------------
class AgentOut(ORMBase):
    id: int
    code: str
    name: str
    role: str
    emoji: str
    color: str
    description: str
    domain: str
    enabled: bool
    total_runs: int


class AgentRunOut(ORMBase):
    id: int
    agent_code: str
    trigger_event: str
    input_summary: str
    output_text: str
    actions: dict | None = None
    status: str
    engine: str
    latency_ms: int
    created_at: datetime


class AgentRunRequest(BaseModel):
    message: str = Field(default="", max_length=2000)
    trigger_event: str = "manual"


class MemoryOut(ORMBase):
    id: int
    agent_code: str
    kind: str
    content: str
    importance: float
    scope: str = "agent"
    status: str = "active"
    # 槽位与覆盖链：superseded 的旧事实不再注入，但保留在链里可回溯
    slot: str = ""
    superseded_by: int | None = None
    superseded_at: datetime | None = None
    last_used_at: datetime | None = None
    created_at: datetime


class MemoryChainOut(BaseModel):
    """一条记忆的完整口径链：从最早到最新，最新那条是当前生效值。"""

    slot: str
    values: list[MemoryOut]
    current_id: int | None = None


class MemoryCreate(BaseModel):
    content: str = Field(min_length=2, max_length=500)
    agent_code: str = ""
    scope: str = "agent"
    importance: float = 0.7


class MemoryUpdate(BaseModel):
    content: str | None = Field(default=None, max_length=500)
    scope: str | None = None
    importance: float | None = None


# ---------------- 记忆体检 ----------------
class MemoryBrief(BaseModel):
    id: int
    agent_code: str
    content: str
    scope: str
    kind: str
    importance: float
    created_at: str | None = None


class MemoryNoiseItem(MemoryBrief):
    reason: str


class MemoryDuplicateGroup(BaseModel):
    keep: MemoryBrief
    drops: list[MemoryBrief]
    size: int
    similarity: float


class MemoryConflict(BaseModel):
    a: MemoryBrief
    b: MemoryBrief
    reason: str
    level: str = "low"
    similarity: float


class MemorySnapshotGroup(BaseModel):
    keep: MemoryBrief
    drops: list[MemoryBrief]
    size: int
    reason: str


class MemoryHealth(BaseModel):
    total: int
    active: int
    archived: int
    health_score: int
    noise: list[MemoryNoiseItem]
    snapshots: list[MemorySnapshotGroup]
    duplicates: list[MemoryDuplicateGroup]
    conflicts: list[MemoryConflict]
    summary: str


class MemoryResolveIn(BaseModel):
    action: str = Field(description="keep / merge / delete / archive_noise")
    keep_id: int | None = None
    drop_ids: list[int] = Field(default_factory=list)
    merged: str = ""


# ---------------- Goal ----------------
class GoalOut(ORMBase):
    id: int
    title: str
    domain: str
    description: str
    progress: int
    status: str
    target_date: date | None = None
    created_at: datetime
    task_total: int = 0
    task_done: int = 0


class GoalCreate(BaseModel):
    title: str = Field(min_length=1, max_length=128)
    domain: str = "knowledge"
    description: str = ""
    target_date: date | None = None


class GoalDecomposeIn(BaseModel):
    """目标反推入参。"""

    title: str = Field(min_length=2, max_length=128)
    domain: str | None = None
    target_date: date | None = None
    use_llm: bool = True


class GoalUpdate(BaseModel):
    title: str | None = None
    domain: str | None = None
    description: str | None = None
    # 不开放 progress：它由关联任务的完成率派生（见 stats.sync_goal_progress）。
    # 之前允许传，但任务一变动就被重算覆盖，等于给了个会自己变回去的开关。
    status: str | None = None
    target_date: date | None = None


# ---------------- Task ----------------
class TaskOut(ORMBase):
    id: int
    goal_id: int | None = None
    title: str
    notes: str
    domain: str
    priority: int
    status: str
    xp_reward: int
    due_date: date | None = None
    completed_at: datetime | None = None
    created_at: datetime


class TaskCreate(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    goal_id: int | None = None
    notes: str = ""
    domain: str = "efficiency"
    priority: int = Field(default=2, ge=1, le=4)
    xp_reward: int = Field(default=20, ge=0, le=500)
    due_date: date | None = None


class TaskUpdate(BaseModel):
    title: str | None = None
    notes: str | None = None
    domain: str | None = None
    priority: int | None = Field(default=None, ge=1, le=4)
    status: str | None = None
    goal_id: int | None = None
    due_date: date | None = None


class TaskCompleteResult(BaseModel):
    task: TaskOut
    xp_gained: int
    level_up: bool
    new_level: int
    total_xp: int
    agent_output: str = ""
    agent_code: str = ""


# ---------------- Habit ----------------
class HabitOut(ORMBase):
    id: int
    name: str
    domain: str
    icon: str
    frequency: str
    target_per_week: int
    streak: int
    best_streak: int
    total_checkins: int
    last_checkin: date | None = None
    checked_today: bool = False
    week_days: list[bool] = []


class HabitCreate(BaseModel):
    name: str = Field(min_length=1, max_length=96)
    domain: str = "health"
    icon: str = "✅"
    frequency: str = "daily"
    target_per_week: int = Field(default=7, ge=1, le=7)


class CheckinResult(BaseModel):
    habit: HabitOut
    xp_gained: int
    streak: int
    agent_output: str = ""


# ---------------- Journal ----------------
class JournalOut(ORMBase):
    id: int
    title: str
    content: str
    mood: int
    energy: int
    tags: str
    ai_reply: str
    created_at: datetime


class JournalCreate(BaseModel):
    title: str = Field(default="", max_length=160)
    content: str = Field(min_length=1)
    mood: int = Field(default=3, ge=1, le=5)
    energy: int = Field(default=3, ge=1, le=5)
    tags: str = ""


# ---------------- Insight / Event ----------------
class InsightOut(ORMBase):
    id: int
    agent_code: str
    title: str
    content: str
    period: str
    score: int
    created_at: datetime
    conversation_id: int | None = None


class EventOut(ORMBase):
    id: int
    type: str
    source: str
    title: str
    payload: dict | None = None
    created_at: datetime


# ---------------- Dashboard ----------------
class RadarItem(BaseModel):
    domain: str
    label: str
    score: int
    color: str


class LevelInfo(BaseModel):
    level: int
    level_name: str
    xp: int
    xp_in_level: int
    xp_for_next: int
    progress: int


class TodayStats(BaseModel):
    tasks_total: int
    tasks_done: int
    tasks_planned: int = 0
    habits_total: int
    habits_done: int
    focus_score: int
    journal_written: bool


class WeeklyPoint(BaseModel):
    day: str
    date: str
    xp: int
    tasks: int


class DashboardOverview(BaseModel):
    user: UserOut
    level: LevelInfo
    streak: int
    today: TodayStats
    radar: list[RadarItem]
    weekly: list[WeeklyPoint]
    agents: list[AgentOut]
    recent_events: list[EventOut]
    top_tasks: list[TaskOut]
    quote: str
    llm_enabled: bool


# ---------------- Conversation ----------------
class CitationOut(BaseModel):
    """一条被引用的依据。编号对应用户在回答里看到的 [1][2]。"""

    ref: int
    kind: str  # journal / goal / task / decision / memory / reflection
    kind_label: str
    id: int
    title: str
    snippet: str
    score: float = 0.0
    # 原文所在页面，前端可直接跳过去
    link: str = ""
    # 模型是否真的在正文里标注了这条。false 表示「检索到但没被引用」，
    # 前端要区别展示，不能把没引用过的当成依据
    cited: bool = True


class MessageOut(ORMBase):
    id: int
    role: str
    content: str
    engine: str
    latency_ms: int
    feedback: int | None = None
    feedback_note: str = ""
    # 回答引用的依据；重开历史会话时也能点开当时的原文
    citations: list[CitationOut] = []
    # 回答忠实度（0~1）。None 表示这条没评（老数据，或评测本身出错）
    faith_score: float | None = None
    faith_detail: dict | None = None
    # 这一轮给过的追问按钮。重开历史会话时要用它恢复按钮，
    # 否则一刷新就退回静态默认文案，用户立刻发现「按钮是假的」。
    followups: list[str] = []

    @field_validator("citations", mode="before")
    @classmethod
    def _none_to_empty(cls, v):
        return v or []

    @field_validator("followups", mode="before")
    @classmethod
    def _followups_none_to_empty(cls, v):
        return v or []
    created_at: datetime


class FeedbackRequest(BaseModel):
    value: int = Field(description="1 有用 / -1 没用 / 0 取消")
    note: str = Field(default="", max_length=200)


class QualityOut(BaseModel):
    agent_code: str
    rated: int
    positive: int
    negative: int
    adoption_rate: float
    total_replies: int


class FeedbackResult(BaseModel):
    message: MessageOut
    quality: QualityOut | None = None
    memory_id: int | None = None


class ConversationOut(ORMBase):
    id: int
    agent_code: str
    title: str
    message_count: int
    created_at: datetime
    updated_at: datetime
    messages: list[MessageOut] = []


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    conversation_id: int | None = None


class ActionOut(BaseModel):
    """一次工具调用的执行记录。"""

    name: str
    label: str
    ok: bool
    summary: str
    args: dict = {}
    before: dict | None = None
    after: dict | None = None
    run_id: int | None = None
    index: int | None = None
    undoable: bool = False
    undone: bool = False
    # 匹配到多个候选时不猜，把选项交回前端让用户点
    need_choice: bool = False
    options: list[dict] = []


class ChatResult(BaseModel):
    conversation_id: int
    conversation_title: str
    reply: MessageOut
    engine: str
    suggestions: list[str] = []
    actions: list[ActionOut] = []
    # 本次回答用到了哪些依据；空数组表示「没有检索到相关记录」，不是没检索
    citations: list[CitationOut] = []
    # 检索本身有没有跑起来（关掉检索时是 false）
    retrieval_used: bool = False
    # 这次回答的忠实度判定。null 表示没评出来，不影响回答本身
    faith: dict | None = None


# ---------------- 自我反思 ----------------
class ReflectionLesson(BaseModel):
    text: str
    kind: str = "pattern"  # pattern / failure / strength
    evidence: str = ""


class ReflectionFinding(BaseModel):
    key: str
    label: str
    value: str
    level: str = "info"  # info / warn / good


class ReflectionOut(ORMBase):
    id: int
    agent_code: str
    window_days: int
    sample_size: int
    metrics: dict = {}
    findings: list[ReflectionFinding] = []
    lessons: list[ReflectionLesson] = []
    version: int = 1
    status: str = "active"
    engine: str = "rule"
    created_at: datetime

    @field_validator("metrics", "findings", "lessons", mode="before")
    @classmethod
    def _none_to_default(cls, v, info):
        """JSON 列可能是 NULL，前端不该为这个写判空。"""
        if v is not None:
            return v
        return {} if info.field_name == "metrics" else []


class ReflectionRunIn(BaseModel):
    agent_code: str = Field(min_length=1, max_length=32)
    window_days: int = Field(default=14, ge=3, le=180)
    use_llm: bool = True


class ReflectionApplyIn(BaseModel):
    pass


class ReflectionStatsOut(BaseModel):
    """反思面板的顶部汇总：哪些 Agent 有生效经验、平均分多少。"""

    agents: list[dict] = []
    total: int = 0
    active: int = 0


# ---------------- Task parse ----------------
class TaskParseRequest(BaseModel):
    text: str = Field(min_length=1, max_length=300)


class TaskParseResult(BaseModel):
    title: str
    domain: str
    priority: int
    due_date: date | None = None
    xp_reward: int
    confidence: float
    source: str
    matched: dict = {}


# ---------------- Intent routing ----------------
class RouteRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


class RouteResult(BaseModel):
    agent_code: str
    agent_name: str
    agent_role: str
    emoji: str
    color: str
    reason: str
    method: str
    confidence: float
    conversation_id: int
    reply: MessageOut
    actions: list[ActionOut] = []
    citations: list[CitationOut] = []
    retrieval_used: bool = False
    faith: dict | None = None
    # 分派之后的追问：和 /agents/{code}/chat 用同一套生成逻辑
    suggestions: list[str] = []


# ---------------- Notifications ----------------
class NotificationOut(ORMBase):
    id: int
    type: str
    title: str
    content: str
    agent_code: str
    level: str
    read: bool
    payload: dict | None = None
    created_at: datetime


class UnreadCount(BaseModel):
    unread: int
    total: int


# ---------------- Debates ----------------
class DebateOut(ORMBase):
    id: int
    topic: str
    participants: list | None = None
    transcript: list | None = None
    conclusion: str
    rounds: int
    created_at: datetime


class DebateCreate(BaseModel):
    topic: str = Field(default="", max_length=160)


# ---------------- Automations ----------------
class AutomationOut(ORMBase):
    id: int
    name: str
    agent_code: str
    prompt: str
    freq: str
    weekday: int | None = None
    day_of_month: int | None = None
    hour: int
    minute: int
    enabled: bool
    last_run_at: datetime | None = None
    last_status: str = ""
    last_output: str = ""
    run_count: int = 0
    created_at: datetime
    # 两个计算字段，路由里补
    agent_name: str = ""
    schedule_label: str = ""


class AutomationCreate(BaseModel):
    text: str = Field(default="", description="一句话，如「每周日晚上 8 点帮我复盘这周」")
    name: str = Field(default="", max_length=80)
    agent_code: str = Field(default="", description="留空则按指令内容自动选")
    prompt: str = ""
    freq: str | None = None
    weekday: int | None = Field(default=None, ge=0, le=6)
    day_of_month: int | None = Field(default=None, ge=1, le=31)
    hour: int | None = Field(default=None, ge=0, le=23)
    minute: int | None = Field(default=None, ge=0, le=59)
    enabled: bool = True


class AutomationUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=80)
    agent_code: str | None = None
    prompt: str | None = None
    freq: str | None = None
    weekday: int | None = Field(default=None, ge=0, le=6)
    day_of_month: int | None = Field(default=None, ge=1, le=31)
    hour: int | None = Field(default=None, ge=0, le=23)
    minute: int | None = Field(default=None, ge=0, le=59)
    enabled: bool | None = None


# ---------------- Plans ----------------
class PlanStep(BaseModel):
    tool: str
    label: str = ""
    args: dict = {}
    desc: str = ""
    ok: bool | None = None
    summary: str = ""
    before: dict | None = None
    after: dict | None = None


class PlanOut(ORMBase):
    id: int
    agent_code: str
    title: str
    summary: str = ""
    steps: list[PlanStep] = []
    status: str
    conversation_id: int | None = None
    executed_at: datetime | None = None
    created_at: datetime
    agent_name: str = ""
    run_id: int | None = None


class PlanExecuteResult(BaseModel):
    plan: PlanOut
    executed: int
    failed: int
    run_id: int | None = None


class TeamMemberOut(BaseModel):
    code: str
    name: str
    role: str = ""
    emoji: str = ""
    color: str = ""
    angle: str = ""
    reply: str = ""
    latency_ms: int = 0
    engine: str = ""


class TeamSolveIn(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    agents: list[str] | None = None


class TeamSolveOut(BaseModel):
    question: str
    primary: str
    reason: str = ""
    members: list[TeamMemberOut] = []
    synthesis: str = ""
    run_id: int | None = None


# ---------------- Triggers（条件触发） ----------------
class TriggerCondition(BaseModel):
    """组合条件里的一条。

    和单条件规则的扁平字段同构，只是多套一层数组——
    这样前端渲染一行条件的代码可以复用，不用写两套。
    """

    metric: str = Field(min_length=1, max_length=32)
    op: str = ">="
    threshold: float = 3
    window_days: int = Field(default=7, ge=1, le=90)
    target: str = Field(default="", max_length=64)


class TriggerOut(ORMBase):
    id: int
    name: str
    metric: str
    op: str
    threshold: float
    window_days: int
    target: str = ""
    agent_code: str
    level: str
    cooldown_hours: int
    hint: str = ""
    enabled: bool
    builtin: bool
    last_fired_at: datetime | None = None
    fire_count: int = 0
    created_at: datetime
    conditions: list[TriggerCondition] = []
    logic: str = "and"
    # 计算字段，路由里补
    metric_label: str = ""
    condition_label: str = ""
    agent_name: str = ""
    cooling_hours: int = 0
    combo: bool = False

    @field_validator("conditions", mode="before")
    @classmethod
    def _none_to_empty(cls, v):  # noqa: ANN001
        """JSON 列在单条件规则上是 NULL，不是 []。这里统一成空列表，
        前端就不用写 `rule.conditions?.length` 这种防御代码。"""
        return v or []


class TriggerCreate(BaseModel):
    name: str = Field(default="", max_length=80)
    # metric 在组合模式下不填，但保留默认值让老前端不用改
    metric: str = Field(default="", max_length=32)
    op: str = ">="
    threshold: float = 3
    window_days: int = Field(default=7, ge=1, le=90)
    target: str = Field(default="", max_length=64)
    conditions: list[TriggerCondition] | None = None
    logic: str = "and"
    agent_code: str = "guardian"
    level: str = "warn"
    cooldown_hours: int = Field(default=24, ge=1, le=720)
    hint: str = Field(default="", max_length=300)
    enabled: bool = True


class TriggerUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=80)
    metric: str | None = None
    op: str | None = None
    threshold: float | None = None
    window_days: int | None = Field(default=None, ge=1, le=90)
    target: str | None = Field(default=None, max_length=64)
    # 传 [] 表示「退回单条件」，传 null 表示「不改」
    conditions: list[TriggerCondition] | None = None
    logic: str | None = None
    agent_code: str | None = None
    level: str | None = None
    cooldown_hours: int | None = Field(default=None, ge=1, le=720)
    hint: str | None = Field(default=None, max_length=300)
    enabled: bool | None = None


class ConditionEvalOut(BaseModel):
    """试运行时每条条件各自的算法结果。"""

    metric: str
    label: str = ""
    value: float | None = None
    unit: str = ""
    threshold: float = 0
    op: str = ">="
    hit: bool = False
    detail: str = ""
    samples: list[str] = []
    comparable: bool = True


class TriggerEvalOut(BaseModel):
    trigger_id: int = 0
    name: str = ""
    metric: str
    label: str = ""
    value: float | None = None
    unit: str = ""
    threshold: float = 0
    op: str = ">="
    hit: bool = False
    detail: str = ""
    samples: list[str] = []
    comparable: bool = True
    advice: str = ""
    cooling_hours: int = 0
    combo: bool = False
    logic: str = "and"
    parts: list[ConditionEvalOut] = []


class MetricMeta(BaseModel):
    key: str
    label: str
    unit: str = ""
    hint: str = ""
    op: str = ">="
    threshold: float = 0


# ---------------- Decisions（决策日志） ----------------
class DecisionOut(ORMBase):
    id: int
    kind: str
    title: str
    rationale: list[str] = []
    inputs: dict = {}
    confidence: float = 0.6
    engine: str = "rule"
    agent_code: str = ""
    ref_type: str = ""
    ref_id: int | None = None
    outcome: str = "pending"
    outcome_note: str = ""
    decided_at: datetime | None = None
    review_at: datetime | None = None
    reviewed_at: datetime | None = None
    verdict: str = ""
    verdict_note: str = ""
    created_at: datetime
    # 计算字段
    kind_label: str = ""
    agent_name: str = ""
    verdict_label: str = ""
    review_due: bool = False


class DecisionMarkIn(BaseModel):
    outcome: str = Field(description="accepted / rejected / ignored / pending")
    note: str = Field(default="", max_length=255)


class DecisionReviewIn(BaseModel):
    verdict: str = Field(description="right / wrong / mixed；空字符串表示撤销回看")
    note: str = Field(default="", max_length=255)


class DecisionBucket(BaseModel):
    total: int = 0
    accepted: int = 0
    rejected: int = 0
    pending: int = 0
    ignored: int = 0
    judged: int = 0
    rate: float = 0.0


class DecisionKindStat(DecisionBucket):
    kind: str
    label: str = ""


class DecisionAgentStat(DecisionBucket):
    agent_code: str


class DecisionStatsOut(BaseModel):
    days: int = 30
    overall: DecisionBucket
    by_kind: list[DecisionKindStat] = []
    by_agent: list[DecisionAgentStat] = []


class CalibrationBucket(BaseModel):
    low: float = 0
    high: float = 1
    label: str = ""
    total: int = 0
    right: int = 0
    mixed: int = 0
    accuracy: float = 0.0


class DecisionKindQuality(BaseModel):
    kind: str
    label: str = ""
    total: int = 0
    right: int = 0
    wrong: int = 0
    mixed: int = 0
    accuracy: float = 0.0


class DecisionQualityOut(BaseModel):
    days: int = 90
    reviewed: int = 0
    due: int = 0
    pending: int = 0
    right: int = 0
    wrong: int = 0
    mixed: int = 0
    accuracy: float = 0.0
    coverage: float = 0.0
    calibration: list[CalibrationBucket] = []
    by_kind: list[DecisionKindQuality] = []


# ---------------- TimeBlocks（时间块排程） ----------------
class TimeBlockOut(ORMBase):
    id: int
    task_id: int | None = None
    title: str
    start_at: datetime
    end_at: datetime
    kind: str = "work"
    note: str = ""
    status: str = "planned"
    source: str = "manual"
    created_at: datetime
    # 计算字段
    minutes: int = 0
    time_label: str = ""


class TimeBlockCreate(BaseModel):
    title: str = Field(default="", max_length=120)
    start_at: datetime
    end_at: datetime
    kind: str = "work"
    note: str = Field(default="", max_length=255)
    task_id: int | None = None
    status: str = "planned"
    # 重叠时是否强行插入。默认拒绝——两个块同时占一个时段物理上做不到
    force: bool = False


class TimeBlockUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=120)
    start_at: datetime | None = None
    end_at: datetime | None = None
    kind: str | None = None
    note: str | None = Field(default=None, max_length=255)
    status: str | None = None
    force: bool = False


class BlockConflict(BaseModel):
    a_id: int
    b_id: int
    a_title: str
    b_title: str
    at: str
    minutes: int


class DayWindow(BaseModel):
    start: str = "09:00"
    end: str = "21:00"
    minutes: int = 0


class DayPlanOut(BaseModel):
    date: str
    blocks: list[TimeBlockOut] = []
    conflicts: list[BlockConflict] = []
    window: DayWindow = DayWindow()
    planned_min: int = 0
    work_min: int = 0
    free_min: int = 0
    load: float = 0.0
    done: int = 0
    total: int = 0


class AutoPlanIn(BaseModel):
    date: str = ""
    start: str = "09:00"
    end: str = "21:00"
    slot_min: int = Field(default=30, ge=10, le=240)
    skip_lunch: bool = True
    limit: int = Field(default=12, ge=1, le=30)
    # 往后看几天。只看今天到期的话，每件事都拖到到期那天才做
    horizon: int = Field(default=3, ge=0, le=14)
    replace_auto: bool = True


class UnscheduledTask(BaseModel):
    task_id: int
    title: str
    reason: str


class AutoPlanOut(BaseModel):
    date: str
    slot_min: int
    created: int = 0
    blocks: list[TimeBlockOut] = []
    unscheduled: list[UnscheduledTask] = []
    window: DayWindow = DayWindow()


# ---------------- 批量录入 ----------------
class BulkParseIn(BaseModel):
    text: str = Field(default="", max_length=8000)
    # 默认不逐行调模型：20 行就是 20 次请求，慢且贵
    use_llm: bool = False


class BulkItemOut(BaseModel):
    line_no: int
    raw: str = ""
    title: str
    domain: str = "efficiency"
    priority: int = 2
    due_date: str | None = None
    xp_reward: int = 20
    confidence: float = 0.5
    source: str = "rule"
    matched: dict = {}
    # 和已有任务重复时给出那个任务的 id
    dup_of: int | None = None
    # 和本批前面某行重复时给出行号
    dup_line: int | None = None


class BulkParseOut(BaseModel):
    items: list[BulkItemOut] = []
    total: int = 0
    duplicates: int = 0
    skipped: int = 0


class BulkCreateItem(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    domain: str = "efficiency"
    priority: int = Field(default=2, ge=1, le=4)
    due_date: str | None = None
    xp_reward: int = 20


class BulkCreateIn(BaseModel):
    items: list[BulkCreateItem] = []
    # 重复的任务默认跳过，用户明确说「还是要建」时传 true
    allow_duplicate: bool = False


class BulkCreateOut(BaseModel):
    created: int = 0
    skipped: int = 0
    tasks: list[TaskOut] = []


# ---------------- 知识库 / RAG ----------------
class DocumentOut(ORMBase):
    id: int
    title: str
    content: str
    source: str = "manual"
    doc_type: str = "note"
    tags: str = ""
    char_count: int = 0
    chunk_count: int = 0
    status: str = "active"
    created_at: datetime
    updated_at: datetime


class DocumentBrief(ORMBase):
    """列表用：不带全文，否则一页几十篇文档会把响应撑到几 MB。"""

    id: int
    title: str
    source: str = "manual"
    doc_type: str = "note"
    tags: str = ""
    char_count: int = 0
    chunk_count: int = 0
    status: str = "active"
    created_at: datetime
    updated_at: datetime


class DocumentCreate(BaseModel):
    title: str = Field(default="", max_length=160)
    content: str = Field(min_length=2)
    source: str = "manual"
    doc_type: str = "note"
    tags: str = ""
    chunk_size: int = Field(default=0, ge=0, le=4000)
    chunk_overlap: int = Field(default=-1, ge=-1, le=2000)
    strategy: str = "structure"
    allow_duplicate: bool = False


class DocumentUpdate(BaseModel):
    title: str | None = None
    content: str | None = None
    doc_type: str | None = None
    tags: str | None = None
    status: str | None = None


class ChunkOut(ORMBase):
    id: int
    document_id: int
    ordinal: int
    text: str
    heading: str = ""
    char_start: int = 0
    char_end: int = 0
    vec_provider: str = ""
    vec_model: str = ""
    vec_dim: int = 0


class ChunkPreviewIn(BaseModel):
    """不落库的试切：用户先看块长什么样，再决定要不要导入。"""

    content: str = Field(min_length=2)
    chunk_size: int = Field(default=420, ge=80, le=4000)
    chunk_overlap: int = Field(default=80, ge=0, le=2000)
    strategy: str = "structure"


class KnowledgeStats(BaseModel):
    documents: int = 0
    chunks: int = 0
    stale_chunks: int = 0
    chars: int = 0
    by_type: dict[str, int] = {}
    embedder: dict = {}
    avg_chunk_chars: float = 0.0


class RagRoute(BaseModel):
    route: str
    weight: float = 1.0
    text: str = ""


class RagHit(BaseModel):
    chunk_id: int
    document_id: int
    score: float = 0.0
    title: str = ""
    heading: str = ""


class RagRecallRoute(BaseModel):
    route: str
    weight: float = 1.0
    text: str = ""
    bm25: list[dict] = []
    vec: list[dict] = []


class RagFused(BaseModel):
    chunk_id: int
    document_id: int
    rrf: float = 0.0
    routes: dict = {}


class RagReranked(BaseModel):
    chunk_id: int
    document_id: int
    title: str = ""
    heading: str = ""
    rrf: float = 0.0
    rerank_score: float = 0.0
    features: dict = {}
    final_rank: int = 0


class RagTraceOut(BaseModel):
    query: str = ""
    routes: list[RagRoute] = []
    recall: list[RagRecallRoute] = []
    fused: list[RagFused] = []
    reranked: list[RagReranked] = []
    final: list[dict] = []
    stats: dict = {}
    embedder: dict = {}
    engine: str = "rule"


class RagSearchIn(BaseModel):
    query: str = Field(min_length=1, max_length=255)
    limit: int = Field(default=4, ge=1, le=20)
    use_llm_rerank: bool = False


class EvalCaseOut(ORMBase):
    id: int
    query: str
    expect_ids: list[int] = []
    note: str = ""
    created_at: datetime

    @field_validator("expect_ids", mode="before")
    @classmethod
    def _none_to_list(cls, v):
        return v or []


class EvalCaseCreate(BaseModel):
    query: str = Field(min_length=1, max_length=255)
    expect_ids: list[int] = []
    note: str = ""


class EvalRunIn(BaseModel):
    k: int = Field(default=3, ge=1, le=20)
    use_llm_rerank: bool = False
    with_baseline: bool = True


class ReindexIn(BaseModel):
    doc_id: int | None = None
    chunk_size: int = Field(default=0, ge=0, le=4000)
    chunk_overlap: int = Field(default=-1, ge=-1, le=2000)
    strategy: str = "structure"


# ---------------- 回答忠实度 ----------------
class FaithClaim(BaseModel):
    """一条被核验的断言。逐句展示，用户才能自己判断「这句到底有没有依据」。"""

    text: str
    supported: bool = False
    score: float = 0.0
    ref: int = 0
    cover: float = 0.0
    num_ok: bool = True
    polar_ok: bool = True
    reason: str = ""


class FaithCheckIn(BaseModel):
    """离线评一段回答：把回答和它当时引用的证据一起传进来。"""

    answer: str = Field(min_length=1)
    citations: list[dict] = []


class FaithCheckOut(BaseModel):
    score: float = 0.0
    claims: list[FaithClaim] = []
    total: int = 0
    supported_count: int = 0
    unsupported: list[str] = []
    ghost_refs: list[int] = []
    unused_refs: list[int] = []
    citation_precision: float = 0.0
    cited_count: int = 0
    no_citation: bool = False
    verdict: str = ""


class FaithRecentItem(BaseModel):
    id: int
    conversation_id: int
    agent_code: str = ""
    snippet: str = ""
    score: float | None = None
    verdict: str = ""
    unsupported: list[str] = []
    created_at: datetime


class FaithRecentOut(BaseModel):
    summary: dict = {}
    items: list[FaithRecentItem] = []


# ---------------- 主动访谈 ----------------
class GapChoice(BaseModel):
    """一个可点选的答案。`hint` 写清楚点了会发生什么，别让用户猜。"""

    key: str
    label: str
    hint: str = ""


class InterviewGapOut(ORMBase):
    id: int
    kind: str
    subject: str = ""
    severity: int = 2
    title: str = ""
    question: str
    why: str = ""
    choices: list[GapChoice] = []
    agent_code: str = "reviewer"
    status: str = "pending"
    answer_key: str = ""
    result: str = ""
    snooze_until: datetime | None = None
    created_at: datetime
    answered_at: datetime | None = None

    @field_validator("choices", mode="before")
    @classmethod
    def _none_to_list(cls, v):
        return v or []


class GapAnswerIn(BaseModel):
    key: str = Field(min_length=1, max_length=32)


class GapAnswerOut(BaseModel):
    gap: InterviewGapOut
    message: str = ""


class InterviewStats(BaseModel):
    total: int = 0
    pending: int = 0
    answered: int = 0
    dismissed: int = 0
    expired: int = 0
    answer_rate: float = 0.0
    by_kind: dict[str, int] = {}
    detectors: int = 0


class InterviewRefreshOut(BaseModel):
    created: int = 0
    refreshed: int = 0
    expired: int = 0
    total: int = 0
    pending: int = 0


# ---------------- What-if 沙盘 ----------------
class SimulateIn(BaseModel):
    horizon_days: int = Field(default=90, ge=7, le=365)
    extra_minutes_per_day: int = Field(default=0, ge=0, le=480)
    extra_tasks_per_week: int = Field(default=0, ge=0, le=50)
    # None = 不假设习惯率变化；0~1 = 目标打卡率
    habit_rate_target: float | None = Field(default=None, ge=0, le=1)
    focus_domain: str = "efficiency"


class SimulateSolveIn(BaseModel):
    """反向求解入参：给目标，要投入。"""

    domain: str = "knowledge"
    target_score: int = Field(default=90, ge=1, le=100)
    horizon_days: int = Field(default=90, ge=7, le=365)
