export interface User {
  id: number
  name: string
  motto: string
  avatar: string
  level: number
  xp: number
  // 老数据（seed 出来的 1 号用户）没有邮箱，所以是可选的
  email?: string | null
}

export interface AuthStatus {
  required: boolean
  register_open: boolean
  token_ttl: number
}

export interface AuthToken {
  token: string
  expires_at: number
  user: User
}

export interface AuthContextInfo {
  request_state: number | null
  context_var: number | null
  consistent: boolean
  user_id: number
}

export interface LevelInfo {
  level: number
  level_name: string
  xp: number
  xp_in_level: number
  xp_for_next: number
  progress: number
}

export interface RadarItem {
  domain: string
  label: string
  score: number
  color: string
}

export interface TodayStats {
  tasks_total: number
  tasks_done: number
  tasks_planned: number
  habits_total: number
  habits_done: number
  focus_score: number
  journal_written: boolean
}

export interface WeeklyPoint {
  day: string
  date: string
  xp: number
  tasks: number
}

export interface Agent {
  id: number
  code: string
  name: string
  role: string
  emoji: string
  color: string
  description: string
  domain: string
  enabled: boolean
  total_runs: number
}

export interface AgentRun {
  id: number
  agent_code: string
  trigger_event: string
  input_summary: string
  output_text: string
  actions: Record<string, unknown> | null
  status: string
  engine: string
  latency_ms: number
  created_at: string
}

export interface Memory {
  id: number
  agent_code: string
  kind: string
  content: string
  importance: number
  scope: 'global' | 'agent'
  status: 'active' | 'archived' | 'superseded'
  slot: string
  superseded_by: number | null
  superseded_at: string | null
  last_used_at: string | null
  created_at: string
}

export interface MemoryChain {
  slot: string
  values: Memory[]
  current_id: number | null
}

export interface MemoryBrief {
  id: number
  agent_code: string
  content: string
  scope: string
  kind: string
  importance: number
  created_at: string | null
}

export interface MemoryNoiseItem extends MemoryBrief {
  reason: string
}

export interface MemoryDuplicateGroup {
  keep: MemoryBrief
  drops: MemoryBrief[]
  size: number
  similarity: number
}

export interface MemoryConflict {
  a: MemoryBrief
  b: MemoryBrief
  reason: string
  level: string
  similarity: number
}

export interface MemorySnapshotGroup {
  keep: MemoryBrief
  drops: MemoryBrief[]
  size: number
  reason: string
}

export interface MemoryHealth {
  total: number
  active: number
  archived: number
  health_score: number
  noise: MemoryNoiseItem[]
  snapshots: MemorySnapshotGroup[]
  duplicates: MemoryDuplicateGroup[]
  conflicts: MemoryConflict[]
  summary: string
}

export interface Quality {
  agent_code: string
  rated: number
  positive: number
  negative: number
  adoption_rate: number
  total_replies: number
}

export interface Goal {
  id: number
  title: string
  domain: string
  description: string
  progress: number
  status: string
  target_date: string | null
  created_at: string
  task_total: number
  task_done: number
}

export interface Task {
  id: number
  goal_id: number | null
  title: string
  notes: string
  domain: string
  priority: number
  status: string
  xp_reward: number
  due_date: string | null
  completed_at: string | null
  created_at: string
}

export interface TaskCompleteResult {
  task: Task
  xp_gained: number
  level_up: boolean
  new_level: number
  total_xp: number
  agent_output: string
  agent_code: string
}

export interface Habit {
  id: number
  name: string
  domain: string
  icon: string
  frequency: string
  target_per_week: number
  streak: number
  best_streak: number
  total_checkins: number
  last_checkin: string | null
  checked_today: boolean
  week_days: boolean[]
}

export interface CheckinResult {
  habit: Habit
  xp_gained: number
  streak: number
  agent_output: string
}

export interface Journal {
  id: number
  title: string
  content: string
  mood: number
  energy: number
  tags: string
  ai_reply: string
  created_at: string
}

export interface Insight {
  id: number
  agent_code: string
  title: string
  content: string
  period: string
  score: number
  created_at: string
  conversation_id?: number | null
}

export interface EventItem {
  id: number
  type: string
  source: string
  title: string
  payload: Record<string, unknown> | null
  created_at: string
}

export interface Overview {
  user: User
  level: LevelInfo
  streak: number
  today: TodayStats
  radar: RadarItem[]
  weekly: WeeklyPoint[]
  agents: Agent[]
  recent_events: EventItem[]
  top_tasks: Task[]
  quote: string
  llm_enabled: boolean
}

export const AGENT_META: Record<string, { name: string; role: string; emoji: string; color: string }> = {
  planner: { name: '阿序', role: '日程规划师', emoji: '🗓️', color: '#7c5cff' },
  coach: { name: '知微', role: '学习教练', emoji: '🎓', color: '#22d3ee' },
  guardian: { name: '守夜', role: '健康管家', emoji: '💪', color: '#34d399' },
  banker: { name: '持盈', role: '财务官', emoji: '💰', color: '#fbbf24' },
  reviewer: { name: '照见', role: '复盘官', emoji: '🔍', color: '#f472b6' },
}

export const DOMAINS: Record<string, { label: string; color: string }> = {
  knowledge: { label: '知识', color: '#22d3ee' },
  health: { label: '健康', color: '#34d399' },
  efficiency: { label: '效率', color: '#7c5cff' },
  finance: { label: '财务', color: '#fbbf24' },
  mind: { label: '心智', color: '#f472b6' },
}

export const PRIORITY_LABEL: Record<number, string> = {
  1: 'P1',
  2: 'P2',
  3: 'P3',
  4: 'P4',
}

export interface ChatMessage {
  id: number
  role: 'user' | 'assistant'
  content: string
  engine: string
  latency_ms: number
  feedback: number | null
  feedback_note: string
  citations?: Citation[]
  /** 这一轮给过的追问按钮。刷新/重开会话时用它恢复，不然会退回静态默认文案 */
  followups?: string[]
  created_at: string
}

/** 回答引用的一条依据。cited=false 表示「检索到但模型没在正文里标注」。 */
export interface Citation {
  ref: number
  kind: string
  kind_label: string
  id: number
  title: string
  snippet: string
  score: number
  link: string
  cited: boolean
}

export interface ReflectionLesson {
  text: string
  kind: string
  evidence: string
}

export interface ReflectionFinding {
  key: string
  label: string
  value: string
  level: 'info' | 'warn' | 'good'
}

export interface Reflection {
  id: number
  agent_code: string
  window_days: number
  sample_size: number
  metrics: Record<string, number>
  findings: ReflectionFinding[]
  lessons: ReflectionLesson[]
  version: number
  status: 'active' | 'superseded' | 'rolled_back'
  engine: string
  created_at: string
}

export interface ReflectionSummary {
  agents: {
    agent_code: string
    version: number
    status: string
    lessons: number
    sample_size: number
    engine: string
    created_at: string | null
  }[]
  total: number
  active: number
}

export interface FeedbackResult {
  message: ChatMessage
  quality: Quality | null
  memory_id: number | null
}

export interface Conversation {
  id: number
  agent_code: string
  title: string
  message_count: number
  created_at: string
  updated_at: string
  messages: ChatMessage[]
}

export interface ActionChoice {
  id: number
  label: string
  sub: string
}

export interface AgentAction {
  name: string
  label: string
  ok: boolean
  summary: string
  args: Record<string, unknown>
  before: Record<string, unknown> | null
  after: Record<string, unknown> | null
  run_id?: number | null
  index?: number | null
  undoable?: boolean
  undone?: boolean
  need_choice?: boolean
  options?: ActionChoice[]
}

export interface ToolSpec {
  name: string
  label: string
  description: string
  risk: string
  examples: string[]
  undoable?: boolean
}

/** 流式对话 `start` 事件。会话 id 先于正文到达，前端可以立刻把地址栏/状态定下来。 */
export interface ChatStreamStart {
  conversation_id: number
  agent: string
  mode: string
  retrieval_used: boolean
  evidence_count: number
}

/** 流式对话 `done` 事件。
 *  和 `ChatResult` 不是一层包装：正文在 `message` 里，`citations` 是顶层。
 *  前端拿它做一次「对账」——用真实落库的消息替换流式拼出来的临时气泡，
 *  顺便拿到真实 message_id 才能点赞点踩。
 */
export interface ChatStreamDone {
  message: ChatMessage
  actions: AgentAction[]
  citations: Citation[]
  suggestions: string[]
  faith: FaithReport | null
  retrieval_used: boolean
  conversation_id: number
}

export interface ChatResult {
  conversation_id: number
  conversation_title: string
  reply: ChatMessage
  engine: string
  suggestions: string[]
  actions: AgentAction[]
  citations: Citation[]
  retrieval_used: boolean
  /** 忠实度判定：每句断言是否被引用支撑。null 表示没评出来，不影响回答本身 */
  faith?: FaithReport | null
}

export interface ParsedTask {
  title: string
  domain: string
  priority: number
  due_date: string | null
  xp_reward: number
  confidence: number
  source: string
  matched: Record<string, unknown>
}

export interface Notification {
  id: number
  type: string
  title: string
  content: string
  agent_code: string
  level: string
  read: boolean
  payload: Record<string, unknown> | null
  created_at: string
}

export interface UnreadCount {
  unread: number
  total: number
}

export interface DebateTurn {
  round: number
  agent_code: string
  name: string
  role: string
  emoji: string
  color: string
  content: string
  engine: string
}

export interface Debate {
  id: number
  topic: string
  participants: string[] | null
  transcript: DebateTurn[] | null
  conclusion: string
  rounds: number
  created_at: string
}

export interface RouteResult {
  agent_code: string
  agent_name: string
  agent_role: string
  emoji: string
  color: string
  reason: string
  method: string
  confidence: number
  conversation_id: number
  reply: ChatMessage
  actions: AgentAction[]
  citations: Citation[]
  retrieval_used: boolean
  faith?: FaithReport | null
  suggestions?: string[]
}

export interface BackupSummary {
  schema_version: number
  user: string
  counts: Record<string, number>
  total_rows: number
  since: string | null
  last_activity: string | null
  formats: string[]
}

export interface Automation {
  id: number
  name: string
  agent_code: string
  agent_name: string
  prompt: string
  freq: 'daily' | 'workday' | 'weekly' | 'monthly'
  weekday: number | null
  day_of_month: number | null
  hour: number
  minute: number
  enabled: boolean
  last_run_at: string | null
  last_status: string
  last_output: string
  run_count: number
  created_at: string
  schedule_label: string
}

export interface PlanStep {
  tool: string
  label: string
  args: Record<string, unknown>
  desc: string
  ok: boolean | null
  summary: string
  before: Record<string, unknown> | null
  after: Record<string, unknown> | null
}

export interface Plan {
  id: number
  agent_code: string
  agent_name: string
  title: string
  summary: string
  steps: PlanStep[]
  status: 'pending' | 'executed' | 'partial' | 'failed' | 'cancelled' | 'undone' | 'expired'
  conversation_id: number | null
  executed_at: string | null
  created_at: string
  run_id?: number | null
}

export interface TeamMember {
  code: string
  name: string
  role: string
  emoji: string
  color: string
  angle: string
  reply: string
  latency_ms: number
  engine: string
}

export interface TeamSolve {
  question: string
  primary: string
  reason: string
  members: TeamMember[]
  synthesis: string
  run_id: number | null
}

export interface TeamPreview {
  primary: string
  members: { code: string; name: string; emoji: string; angle: string }[]
  reason: string
  max_members: number
}

export interface TriggerCondition {
  metric: string
  op: string
  threshold: number
  window_days: number
  target: string
}

export interface Trigger {
  id: number
  name: string
  metric: string
  op: string
  threshold: number
  window_days: number
  target: string
  agent_code: string
  level: string
  cooldown_hours: number
  hint: string
  enabled: boolean
  builtin: boolean
  last_fired_at: string | null
  fire_count: number
  created_at: string
  conditions: TriggerCondition[]
  logic: string
  metric_label: string
  condition_label: string
  agent_name: string
  cooling_hours: number
  combo: boolean
}

export interface MetricMeta {
  key: string
  label: string
  unit: string
  hint: string
  op: string
  threshold: number
}

export interface ConditionEval {
  metric: string
  label: string
  value: number | null
  unit: string
  threshold: number
  op: string
  hit: boolean
  detail: string
  samples: string[]
  comparable: boolean
}

export interface TriggerEval {
  trigger_id: number
  name: string
  metric: string
  label: string
  value: number | null
  unit: string
  threshold: number
  op: string
  hit: boolean
  detail: string
  samples: string[]
  comparable: boolean
  advice: string
  cooling_hours: number
  combo: boolean
  logic: string
  parts: ConditionEval[]
}

export interface Decision {
  id: number
  kind: string
  title: string
  rationale: string[]
  inputs: Record<string, any>
  confidence: number
  engine: string
  agent_code: string
  ref_type: string
  ref_id: number | null
  outcome: string
  outcome_note: string
  decided_at: string | null
  review_at: string | null
  reviewed_at: string | null
  verdict: string
  verdict_note: string
  created_at: string
  kind_label: string
  agent_name: string
  verdict_label: string
  review_due: boolean
}

export interface DecisionBucket {
  total: number
  accepted: number
  rejected: number
  pending: number
  ignored: number
  judged: number
  rate: number
}

export interface DecisionStats {
  days: number
  overall: DecisionBucket
  by_kind: (DecisionBucket & { kind: string; label: string })[]
  by_agent: (DecisionBucket & { agent_code: string })[]
}

export interface CalibrationBucket {
  low: number
  high: number
  label: string
  total: number
  right: number
  mixed: number
  accuracy: number
}

export interface DecisionQuality {
  days: number
  reviewed: number
  due: number
  pending: number
  right: number
  wrong: number
  mixed: number
  accuracy: number
  coverage: number
  calibration: CalibrationBucket[]
  by_kind: { kind: string; label: string; total: number; right: number; wrong: number; mixed: number; accuracy: number }[]
}

export interface TimeBlock {
  id: number
  task_id: number | null
  title: string
  start_at: string
  end_at: string
  kind: string
  note: string
  status: string
  source: string
  created_at: string
  minutes: number
  time_label: string
}

export interface BlockConflict {
  a_id: number
  b_id: number
  a_title: string
  b_title: string
  at: string
  minutes: number
}

export interface DayWindow {
  start: string
  end: string
  minutes: number
}

export interface DayPlan {
  date: string
  blocks: TimeBlock[]
  conflicts: BlockConflict[]
  window: DayWindow
  planned_min: number
  work_min: number
  free_min: number
  load: number
  done: number
  total: number
}

export interface UnscheduledTask {
  task_id: number
  title: string
  reason: string
}

export interface AutoPlanResult {
  date: string
  slot_min: number
  created: number
  blocks: TimeBlock[]
  unscheduled: UnscheduledTask[]
  window: DayWindow
}

export interface BulkItem {
  line_no: number
  raw: string
  title: string
  domain: string
  priority: number
  due_date: string | null
  xp_reward: number
  confidence: number
  source: string
  matched: Record<string, any>
  dup_of: number | null
  dup_line: number | null
}

export interface BulkParseResult {
  items: BulkItem[]
  total: number
  duplicates: number
  skipped: number
}

export interface BulkCreateResult {
  created: number
  skipped: number
  tasks: { id: number; title: string }[]
}

// ---------------- 知识库 / RAG ----------------
export interface DocumentBrief {
  id: number
  title: string
  source: string
  doc_type: string
  tags: string
  char_count: number
  chunk_count: number
  status: string
  created_at: string
  updated_at: string
}

export interface KnowledgeDoc extends DocumentBrief {
  content: string
}

export interface DocChunk {
  id: number
  document_id: number
  ordinal: number
  text: string
  heading: string
  char_start: number
  char_end: number
  vec_provider: string
  vec_model: string
  vec_dim: number
}

export interface EmbedderInfo {
  provider: string
  model: string
  dim: number
  semantic: boolean
  note: string
}

export interface KnowledgeStats {
  documents: number
  chunks: number
  stale_chunks: number
  chars: number
  by_type: Record<string, number>
  embedder: Partial<EmbedderInfo>
  avg_chunk_chars: number
}

export interface RagRoute {
  route: string
  weight: number
  text: string
}

export interface RagHitRef {
  chunk_id: number
  score: number
}

export interface RagRecallRoute {
  route: string
  weight: number
  text: string
  bm25: RagHitRef[]
  vec: RagHitRef[]
}

export interface RagFused {
  chunk_id: number
  document_id: number
  rrf: number
  routes: Record<string, number>
}

export interface RagReranked {
  chunk_id: number
  document_id: number
  title: string
  heading: string
  rrf: number
  rerank_score: number
  features: Record<string, number>
  final_rank: number
}

export interface RagTrace {
  query: string
  routes: RagRoute[]
  recall: RagRecallRoute[]
  fused: RagFused[]
  reranked: RagReranked[]
  final: (Citation & { chunk_id?: number; heading?: string; ordinal?: number; context?: string })[]
  stats: Record<string, number>
  embedder: Partial<EmbedderInfo>
  engine: string
}

export interface EvalCase {
  id: number
  query: string
  expect_ids: number[]
  note: string
  created_at: string
}

export interface EvalMetrics {
  recall: number
  mrr: number
  ndcg: number
  hit: number
  cases: number
  k: number
}

export interface EvalResult {
  full: Partial<EvalMetrics>
  baseline?: Partial<EvalMetrics>
  delta?: Record<string, number>
  details: {
    query: string
    expect: number[]
    got: number[]
    recall: number
    mrr: number
    ndcg: number
    hit: number
    baseline?: { recall: number; mrr: number; ndcg: number; hit: number }
  }[]
  engine: string
  documents?: number
}

export interface ChunkPreview {
  chunks: { ordinal: number; text: string; heading: string; char_start: number; char_end: number }[]
  count: number
  avg_chars: number
  min_chars: number
  max_chars: number
  total_chars: number
}

// ---------------- 回答忠实度 ----------------
export interface FaithClaim {
  text: string
  supported: boolean
  score: number
  ref: number
  cover: number
  num_ok: boolean
  polar_ok: boolean
  reason: string
}

export interface FaithReport {
  score: number
  claims: FaithClaim[]
  total: number
  supported_count: number
  unsupported: string[]
  ghost_refs: number[]
  unused_refs: number[]
  citation_precision: number
  cited_count: number
  no_citation: boolean
  verdict: string
}

export interface FaithRecentItem {
  id: number
  conversation_id: number
  agent_code: string
  snippet: string
  score: number | null
  verdict: string
  unsupported: string[]
  created_at: string
}

export interface FaithRecent {
  summary: {
    count?: number
    avg_score?: number
    low_count?: number
    no_citation_count?: number
    ghost_total?: number
    buckets?: { good: number; fair: number; bad: number }
    note?: string
  }
  items: FaithRecentItem[]
}

// ---------------- 主动访谈 ----------------
export interface GapChoice {
  key: string
  label: string
  hint: string
}

export interface InterviewGap {
  id: number
  kind: string
  subject: string
  severity: number
  title: string
  question: string
  why: string
  choices: GapChoice[]
  agent_code: string
  status: string
  answer_key: string
  result: string
  snooze_until: string | null
  created_at: string
  answered_at: string | null
}

export interface InterviewStats {
  total: number
  pending: number
  answered: number
  dismissed: number
  expired: number
  answer_rate: number
  by_kind: Record<string, number>
  detectors: number
}

export interface GapAnswerResult {
  gap: InterviewGap
  message: string
}

// ---------------- What-if 沙盘 ----------------
export interface SimRates {
  window_days: number
  xp_per_day: number
  tasks_per_week: number
  avg_xp_per_task: number
  habit_rate: number
  habits: number
  journals_per_week: number
  tasks_done: number
  open_tasks: number
  caveat?: string
}

export interface SimRadarRow {
  domain: string
  label: string
  color: string
  score: number
  now: number
}

export interface SimGoalRow {
  id: number
  title: string
  progress: number
  days_left: number | null
  prob_now: number | null
  prob_after: number | null
  note: string
}

export interface SimResult {
  horizon_days: number
  assumptions: {
    extra_minutes_per_day: number
    extra_tasks_per_week: number
    focus_domain: string
    habit_rate_target: number | null
    minutes_per_task: number
  }
  baseline: {
    rates: SimRates
    projected: { xp: number; level: number; level_name: string; tasks: number; radar: SimRadarRow[] }
  }
  scenario: {
    projected: { xp: number; level: number; level_name: string; tasks: number; radar: SimRadarRow[] }
    delta: {
      xp: number
      level: number
      tasks: number
      radar: { domain: string; label: string; from: number; to: number; delta: number }[]
    }
  }
  goals: SimGoalRow[]
  caveat: string
}

// ---------------- Agent 端到端评测台 ----------------
export interface AgentEvalCase {
  id: string
  kind: string
  input: string
  expect: Record<string, unknown>
  got: Record<string, unknown>
  /** 是否通过。后端字段名是 `pass`，JSON 里就叫 pass */
  pass: boolean
  strict: boolean
  note: string
  detail: string
}

export interface AgentEvalKindStat {
  total: number
  scored: number
  passed: number
  accuracy: number
}

export interface AgentEvalRun {
  engine: string
  kinds_run: string[]
  total: number
  scored: number
  passed: number
  failed: number
  accuracy: number
  by_kind: Record<string, AgentEvalKindStat>
  cases: AgentEvalCase[]
  llm_calls: number
  elapsed_ms: number
}

export interface AgentAgentEvalCompareRow {
  engine: string
  label: string
  accuracy: number
  passed: number
  scored: number
  llm_calls: number
}

export interface AgentEvalCompare {
  rows: AgentAgentEvalCompareRow[]
  rule: AgentEvalRun
  auto: AgentEvalRun
  llm: AgentEvalRun | null
  llm_enabled: boolean
  verdict: string
}

export interface AgentEvalCaseSet {
  intent: { id: string; input: string; expect: Record<string, unknown>; strict: boolean; note: string }[]
  parse: { id: string; input: string; expect: Record<string, unknown>; strict: boolean; note: string }[]
  action: { id: string; input: string; expect: Record<string, unknown>; strict: boolean; note: string }[]
  total: number
  fixture_tasks: number
  fixture_habits: number
}

// ---------------- 成本与降级看板 ----------------
export interface CostTotal {
  runs: number
  tokens_in: number
  tokens_out: number
  tokens: number
  cost: number
  cost_per_run: number
  degraded: number
  degrade_rate: number
  llm_runs: number
  llm_rate: number
  avg_latency: number
  p95_latency: number
}

export interface CostTrendRow {
  day: string
  runs: number
  cost: number
  tokens: number
  degraded: number
  avg_latency: number
}

export interface CostAgentRow {
  agent_code: string
  name: string
  runs: number
  cost: number
  tokens: number
  degraded: number
  degrade_rate: number
  avg_latency: number
}

export interface CostSummary {
  window_days: number
  total: CostTotal
  engines: Record<string, number>
  trend: CostTrendRow[]
  agents: CostAgentRow[]
  degrade_reasons: { reason: string; count: number }[]
  price_note: string
  llm_enabled: boolean
  model: string
  legacy_blank: number
}

export interface CostRecentRow {
  id: number
  agent_code: string
  name: string
  trigger: string
  engine: string
  tokens_in: number
  tokens_out: number
  cost: number
  degraded: boolean
  degrade_reason: string
  latency_ms: number
  created_at: string
}

// ---------------- 沙盘反向求解 ----------------
export interface SimSolve {
  domain: string
  label: string
  color: string
  current: number
  target: number
  gap: number
  horizon_days: number
  reachable: boolean
  max_reachable: number
  habit_cap: number | null
  required: {
    extra_done_total: number
    extra_tasks_per_week: number
    extra_minutes_per_day: number
    by: string
  } | null
  alternative: { by: string; habit_rate: number; hint: string } | null
  why_not: string
  note: string
}
