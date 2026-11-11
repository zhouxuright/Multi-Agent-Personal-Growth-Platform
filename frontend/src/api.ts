import type {
  Agent,
  AgentEvalCaseSet,
  AgentEvalCompare,
  AgentEvalRun,
  AgentAction,
  AgentRun,
  Automation,
  AutoPlanResult,
  AuthContextInfo,
  AuthStatus,
  AuthToken,
  BackupSummary,
  BulkCreateResult,
  BulkParseResult,
  ChatResult,
  ChatStreamDone,
  ChatStreamStart,
  CheckinResult,
  Conversation,
  DayPlan,
  Decision,
  DecisionQuality,
  DecisionStats,
  DocChunk,
  DocumentBrief,
  EmbedderInfo,
  CostRecentRow,
  CostSummary,
  EvalCase,
  EvalResult,
  EventItem,
  FaithRecent,
  FaithReport,
  FeedbackResult,
  GapAnswerResult,
  Goal,
  Habit,
  Insight,
  InterviewGap,
  InterviewStats,
  Journal,
  Memory,
  MemoryBrief,
  MemoryChain,
  MemoryHealth,
  MetricMeta,
  Notification,
  Overview,
  KnowledgeDoc,
  KnowledgeStats,
  ParsedTask,
  Plan,
  ChunkPreview,
  RagTrace,
  Quality,
  Debate,
  Reflection,
  ReflectionSummary,
  RouteResult,
  SimRates,
  SimResult,
  SimSolve,
  Task,
  TaskCompleteResult,
  TeamPreview,
  TeamSolve,
  TimeBlock,
  ToolSpec,
  Trigger,
  TriggerEval,
  UnreadCount,
  User,
} from './types'

const BASE = '/api'

const TOKEN_KEY = 'lifeos.token'

/**
 * 令牌失效时广播的事件。
 *
 * 不在这里直接跳登录页：`request()` 不知道当前是不是「不强制登录」模式，
 * 也不知道页面已经渲染到哪一步。交给 App 统一处理——
 * 强制鉴权时清掉令牌回登录页，本地体验时安静降级成 1 号身份。
 */
export const UNAUTHORIZED_EVENT = 'lifeos:unauthorized'

/**
 * 令牌存取。放 localStorage 而不是内存：刷新页面不该被踢下线。
 * 代价是 XSS 能读到它——所以真正上线前要么改成 httpOnly Cookie，
 * 要么把前端所有 dangerouslySetInnerHTML 清干净。这一步留到阶段 2。
 */
export const authStore = {
  get: (): string => {
    try {
      return localStorage.getItem(TOKEN_KEY) || ''
    } catch {
      return ''
    }
  },
  set: (token: string): void => {
    try {
      if (token) localStorage.setItem(TOKEN_KEY, token)
      else localStorage.removeItem(TOKEN_KEY)
    } catch {
      /* 隐私模式下 localStorage 会抛异常，静默降级成未登录 */
    }
  },
  clear: (): void => authStore.set(''),
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  const token = authStore.get()
  if (token) headers.Authorization = `Bearer ${token}`
  const res = await fetch(BASE + path, {
    ...init,
    // 必须合并而不是覆盖：init 带 headers 时直接展开会把 Content-Type 弄丢
    headers: { ...headers, ...((init?.headers as Record<string, string>) || {}) },
  })
  const text = await res.text()
  let payload: any = null
  try {
    payload = text ? JSON.parse(text) : null
  } catch {
    throw new Error(`响应解析失败 (${res.status})`)
  }
  if (!res.ok) {
    // 401 = 令牌过期 / 账号被停用 / 格式不对。清掉本地令牌并广播，
    // 否则前端会一直带着一个死令牌，每个请求都失败但界面毫无提示。
    if (res.status === 401) {
      authStore.clear()
      try {
        window.dispatchEvent(new Event(UNAUTHORIZED_EVENT))
      } catch {
        /* 非浏览器环境（脚本里 import 本模块）没有 window */
      }
    }
    // detail 是 FastAPI 的 HTTPException，message 是我们自己兜底处理器返回的
    throw new Error(payload?.detail || payload?.message || `请求失败 (${res.status})`)
  }
  return payload.data as T
}

const get = <T,>(p: string) => request<T>(p)
const post = <T,>(p: string, body?: unknown) =>
  request<T>(p, { method: 'POST', body: body ? JSON.stringify(body) : undefined })
const patch = <T,>(p: string, body: unknown) =>
  request<T>(p, { method: 'PATCH', body: JSON.stringify(body) })
const del = <T,>(p: string) => request<T>(p, { method: 'DELETE' })

/**
 * 手动消费 SSE。
 *
 * 不能用 `EventSource`：它只支持 GET，而对话必须 POST（消息体和 conversation_id 都在 body 里）。
 * 这里按规范「空行分隔一条记录」来切，`event:` / `data:` 各自累积，
 * 攒够一条再回调——按字节直接切会把 delta 截成半个 JSON，解析报错后整段丢字。
 */
async function streamSSE(
  path: string,
  body: unknown,
  onEvent: (ev: string, data: any) => void,
  signal: AbortSignal,
) {
  // 这条路径不能复用 `request()`（它会把响应读成 JSON，而这里是事件流），
  // 所以令牌要单独加一次。漏了这行，阶段 3 打开强制鉴权后对话会直接 401。
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    Accept: 'text/event-stream',
  }
  const token = authStore.get()
  if (token) headers.Authorization = `Bearer ${token}`
  const res = await fetch(BASE + path, {
    method: 'POST',
    headers,
    body: JSON.stringify(body),
    signal,
  })
  if (!res.ok) {
    // 流还没开始就失败（参数校验 / 404 / 500），这时还是普通 JSON，不是事件流
    const text = await res.text()
    let detail = `请求失败 (${res.status})`
    try {
      detail = JSON.parse(text)?.detail || detail
    } catch {
      /* 非 JSON 错误页，保留状态码提示 */
    }
    throw new Error(detail)
  }
  if (!res.body) throw new Error('当前浏览器不支持流式响应')

  const reader = res.body.getReader()
  const dec = new TextDecoder()
  let buf = ''
  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    // stream:true 让多字节汉字跨 chunk 时不会被切坏
    buf += dec.decode(value, { stream: true })
    let cut = buf.indexOf('\n\n')
    while (cut >= 0) {
      const raw = buf.slice(0, cut)
      buf = buf.slice(cut + 2)
      let ev = 'message'
      const data: string[] = []
      for (const line of raw.split('\n')) {
        const l = line.endsWith('\r') ? line.slice(0, -1) : line
        if (l.startsWith('event:')) ev = l.slice(6).trim()
        else if (l.startsWith('data:')) data.push(l.slice(5).trim())
      }
      if (data.length) {
        let parsed: any = null
        try {
          parsed = JSON.parse(data.join('\n'))
        } catch {
          parsed = null
        }
        if (parsed !== null) {
          try {
            onEvent(ev, parsed)
          } catch (e) {
            // 上层主动抛（比如收到 error 事件）要中断整条流，不能吞掉继续读
            try {
              await reader.cancel()
            } catch {
              /* 已关闭 */
            }
            throw e
          }
        }
      }
      cut = buf.indexOf('\n\n')
    }
  }
}

export const api = {
  health: () => get<Record<string, string>>('/health'),
  overview: () => get<Overview>('/dashboard/overview'),
  me: () => get<User & { level_info: unknown; streak: number }>('/users/me'),

  // ---- 认证（阶段 1 后端已就绪，登录页在阶段 2 接）----
  authStatus: () => get<AuthStatus>('/auth/status'),
  register: (email: string, password: string, name = '') =>
    post<AuthToken>('/auth/register', { email, password, name }),
  login: (email: string, password: string) =>
    post<AuthToken>('/auth/login', { email, password }),
  authMe: () => get<User>('/auth/me'),
  authContext: () => get<AuthContextInfo>('/auth/context'),
  logout: () => post<{ user_id: number }>('/auth/logout'),

  agents: () => get<Agent[]>('/agents'),
  runAgent: (code: string, message = '') =>
    post<AgentRun>(`/agents/${code}/run`, { message, trigger_event: 'manual' }),
  agentRuns: (code: string, limit = 20) => get<AgentRun[]>(`/agents/${code}/runs?limit=${limit}`),
  agentMemories: (code: string, limit = 40) =>
    get<Memory[]>(`/agents/${code}/memories?limit=${limit}`),
  allRuns: (limit = 30) => get<AgentRun[]>(`/runs?limit=${limit}`),
  allMemories: (scope?: 'global' | 'agent', limit = 50) =>
    get<Memory[]>(`/memories?limit=${limit}${scope ? `&scope=${scope}` : ''}`),

  createMemory: (body: { content: string; agent_code?: string; scope?: string; importance?: number }) =>
    post<Memory>('/memories', body),
  updateMemory: (id: number, body: { content?: string; scope?: string; importance?: number }) =>
    patch<Memory>(`/memories/${id}`, body),
  deleteMemory: (id: number) => del<{ deleted: number }>(`/memories/${id}`),
  memoryChain: (id: number) => get<MemoryChain>(`/memories/${id}/chain`),
  supersededMemories: (limit = 50) => get<Memory[]>(`/memories/superseded?limit=${limit}`),

  reflections: (agentCode?: string, limit = 30) =>
    get<Reflection[]>(
      `/reflections?limit=${limit}${agentCode ? `&agent_code=${agentCode}` : ''}`,
    ),
  reflectionSummary: () => get<ReflectionSummary>('/reflections/summary'),
  activeReflection: (code: string) => get<Reflection | null>(`/reflections/active/${code}`),
  runReflection: (body: { agent_code: string; window_days?: number; use_llm?: boolean }) =>
    post<Reflection>('/reflections/run', body),
  rollbackReflection: (id: number) => post<Reflection | null>(`/reflections/${id}/rollback`),

  feedback: (messageId: number, value: number, note = '') =>
    post<FeedbackResult>(`/messages/${messageId}/feedback`, { value, note }),
  quality: () => get<Quality[]>('/quality'),
  agentQuality: (code: string) => get<Quality>(`/agents/${code}/quality`),

  chat: (code: string, message: string, conversationId?: number | null) =>
    post<ChatResult>(`/agents/${code}/chat`, {
      message,
      conversation_id: conversationId ?? null,
    }),
  /**
   * 流式对话。返回 `{ promise, abort }`：
   * `promise` 在 `done` 之后 resolve，`abort()` 用于组件卸载或用户点「停止」。
   *
   * 事件顺序：start → status* → delta* → action* → done，异常时以 error 收尾。
   * `delta` 是增量片段，必须由调用方累加——服务端不会重发全文。
   */
  chatStream: (
    code: string,
    message: string,
    conversationId: number | null,
    h: {
      onStart?: (d: ChatStreamStart) => void
      onStatus?: (text: string) => void
      onDelta?: (text: string) => void
      onAction?: (a: AgentAction) => void
      onDone?: (d: ChatStreamDone) => void
    },
  ) => {
    const ctrl = new AbortController()
    const promise = streamSSE(
      `/agents/${code}/chat/stream`,
      { message, conversation_id: conversationId ?? null },
      (ev, data) => {
        if (ev === 'start') h.onStart?.(data)
        else if (ev === 'status') h.onStatus?.(data.text || '')
        else if (ev === 'delta') h.onDelta?.(data.text || '')
        else if (ev === 'action') h.onAction?.(data)
        else if (ev === 'done') h.onDone?.(data)
        else if (ev === 'error') throw new Error(data.message || data.detail || '生成中断')
      },
      ctrl.signal,
    )
    return { promise, abort: () => ctrl.abort() }
  },
  conversations: (code?: string, limit = 20) =>
    get<Conversation[]>(`/conversations?limit=${limit}${code ? `&agent_code=${code}` : ''}`),
  conversation: (id: number) => get<Conversation>(`/conversations/${id}`),
  deleteConversation: (id: number) => del<{ deleted: number }>(`/conversations/${id}`),

  parseTask: (text: string) => post<ParsedTask>('/tasks/parse', { text }),
  route: (message: string) => post<RouteResult>('/route', { message }),

  goals: () => get<Goal[]>('/goals'),
  createGoal: (body: Partial<Goal>) => post<Goal>('/goals', body),
  updateGoal: (id: number, body: Partial<Goal>) => patch<Goal>(`/goals/${id}`, body),
  deleteGoal: (id: number) => del<{ deleted: number }>(`/goals/${id}`),

  tasks: (query = '') => get<Task[]>(`/tasks${query}`),
  createTask: (body: Partial<Task>) => post<Task>('/tasks', body),
  updateTask: (id: number, body: Partial<Task>) => patch<Task>(`/tasks/${id}`, body),
  completeTask: (id: number) => post<TaskCompleteResult>(`/tasks/${id}/complete`),
  deleteTask: (id: number) => del<{ deleted: number }>(`/tasks/${id}`),

  habits: () => get<Habit[]>('/habits'),
  createHabit: (body: Partial<Habit>) => post<Habit>('/habits', body),
  checkin: (id: number) => post<CheckinResult>(`/habits/${id}/checkin`),
  deleteHabit: (id: number) => del<{ deleted: number }>(`/habits/${id}`),

  journals: (limit = 30) => get<Journal[]>(`/journals?limit=${limit}`),
  createJournal: (body: Partial<Journal>) => post<Journal>('/journals', body),

  insights: () => get<Insight[]>('/insights'),
  generateInsight: (period = 'weekly') => post<Insight>(`/insights/generate?period=${period}`),

  events: (limit = 30) => get<EventItem[]>(`/events?limit=${limit}`),

  notifications: (limit = 30, unreadOnly = false) =>
    get<Notification[]>(`/notifications?limit=${limit}${unreadOnly ? '&unread_only=true' : ''}`),
  unreadCount: () => get<UnreadCount>('/notifications/unread-count'),
  markRead: (id: number) => post<Notification>(`/notifications/${id}/read`),
  markAllRead: () => post<{ updated: number }>('/notifications/read-all'),
  deleteNotification: (id: number) => del<{ deleted: number }>(`/notifications/${id}`),
  triggerNotification: (kind: string, force = true) =>
    post<Notification | null>(`/notifications/trigger?kind=${kind}&force=${force}`),

  debates: (limit = 10) => get<Debate[]>(`/debates?limit=${limit}`),
  createDebate: (topic?: string) => post<Debate>('/debates', { topic: topic || null }),
  debate: (id: number) => get<Debate>(`/debates/${id}`),
  deleteDebate: (id: number) => del<{ deleted: number }>(`/debates/${id}`),

  tools: () => get<ToolSpec[]>('/tools'),
  runTool: (name: string, args: Record<string, unknown>) =>
    post<AgentAction>(`/tools/${name}/run`, { args }),
  undoAction: (runId: number, index: number) =>
    post<AgentAction>(`/tools/undo/${runId}/${index}`),

  backupSummary: () => get<BackupSummary>('/backup/summary'),
  /**
   * 下载备份。**不能用 `<a href>` 直接指向接口**——浏览器发起的导航请求
   * 不会带 `Authorization` 头，打开强制鉴权后这个按钮必然 401，
   * 而且表现为「点了没反应」，最难查。这里先带令牌取回 blob 再触发下载。
   */
  backupDownload: async (format: 'json' | 'markdown'): Promise<void> => {
    const token = authStore.get()
    const path = format === 'json' ? '/backup/export' : '/backup/markdown'
    const res = await fetch(BASE + path, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    })
    if (!res.ok) {
      if (res.status === 401) {
        authStore.clear()
        window.dispatchEvent(new Event(UNAUTHORIZED_EVENT))
      }
      throw new Error(`下载失败 (${res.status})`)
    }
    const blob = await res.blob()
    // 文件名在后端 Content-Disposition 里；跨域部署时浏览器读不到这个头，
    // 所以留一个同样格式的兜底名
    const cd = res.headers.get('Content-Disposition') || ''
    const hit = /filename="?([^"]+)"?/.exec(cd)
    const stamp = new Date().toISOString().slice(0, 10).replace(/-/g, '')
    const fallback = format === 'json' ? `lifeos-backup-${stamp}.json` : `lifeos-archive-${stamp}.md`
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = hit?.[1] || fallback
    document.body.appendChild(a)
    a.click()
    a.remove()
    // 不 revoke 会让 blob 一直占内存，下载大文件时肉眼可见
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  },

  automations: () => get<Automation[]>('/automations'),
  createAutomation: (body: Partial<Automation> & { text?: string }) =>
    post<Automation>('/automations', body),
  updateAutomation: (id: number, body: Partial<Automation>) =>
    patch<Automation>(`/automations/${id}`, body),
  deleteAutomation: (id: number) => del<{ deleted: number }>(`/automations/${id}`),
  runAutomation: (id: number) =>
    post<{ status: string; output: string; automation_id: number }>(`/automations/${id}/run`),

  plans: (status?: string) => get<Plan[]>(`/plans${status ? `?status=${status}` : ''}`),
  plan: (id: number) => get<Plan>(`/plans/${id}`),
  executePlan: (id: number) =>
    post<{ plan: Plan; executed: number; failed: number; run_id: number | null }>(`/plans/${id}/execute`),
  cancelPlan: (id: number) => post<Plan>(`/plans/${id}/cancel`),
  undoPlan: (id: number) => post<{ plan_id: number; undone: number }>(`/plans/${id}/undo`),

  teamPreview: (question: string) =>
    get<TeamPreview>(`/team/preview?question=${encodeURIComponent(question)}`),
  teamSolve: (question: string, agents?: string[]) =>
    post<TeamSolve>('/team/solve', { question, agents: agents && agents.length ? agents : null }),

  memoryHealth: () => get<MemoryHealth>('/memories/health'),
  resolveMemory: (body: {
    action: string
    keep_id?: number
    drop_ids?: number[]
    merged?: string
  }) =>
    post<{ action: string; archived: number; created: MemoryBrief | null }>(
      '/memories/health/resolve',
      body,
    ),
  cleanupMemories: (scope: 'noise' | 'snapshot' | 'all' = 'noise') =>
    post<{ archived: number; scope: string }>(`/memories/cleanup?scope=${scope}`),

  decomposeGoal: (body: {
    title: string
    domain?: string
    target_date?: string
    use_llm?: boolean
  }) => post<Plan>('/goals/decompose', body),

  triggers: () => get<Trigger[]>('/triggers'),
  triggerMetrics: () => get<MetricMeta[]>('/triggers/metrics'),
  createTrigger: (body: Partial<Trigger>) => post<Trigger>('/triggers', body),
  updateTrigger: (id: number, body: Partial<Trigger>) => patch<Trigger>(`/triggers/${id}`, body),
  deleteTrigger: (id: number) => del<{ deleted: number }>(`/triggers/${id}`),
  testTrigger: (id: number) => post<TriggerEval>(`/triggers/${id}/test`),
  runTriggers: (force = true) =>
    post<{ fired: { trigger_id: number; name: string; title: string }[]; count: number }>(
      `/triggers/run?force=${force}`,
    ),

  decisions: (params?: { kind?: string; outcome?: string; limit?: number }) => {
    const q = new URLSearchParams()
    if (params?.kind) q.set('kind', params.kind)
    if (params?.outcome) q.set('outcome', params.outcome)
    q.set('limit', String(params?.limit || 50))
    return get<Decision[]>(`/decisions?${q.toString()}`)
  },
  decisionStats: (days = 30) => get<DecisionStats>(`/decisions/stats?days=${days}`),
  decisionQuality: (days = 90) => get<DecisionQuality>(`/decisions/quality?days=${days}`),
  decisionsDue: (limit = 20) => get<Decision[]>(`/decisions/due?limit=${limit}`),
  markDecision: (id: number, outcome: string, note = '') =>
    post<Decision>(`/decisions/${id}/mark`, { outcome, note }),
  reviewDecision: (id: number, verdict: string, note = '') =>
    post<Decision>(`/decisions/${id}/review`, { verdict, note }),
  deleteDecision: (id: number) => del<{ deleted: number }>(`/decisions/${id}`),

  dayPlan: (date = '', start = '09:00', end = '21:00') =>
    get<DayPlan>(`/blocks/day?date=${date}&start=${start}&end=${end}`),
  blocks: (date = '') => get<TimeBlock[]>(`/blocks?date=${date}`),
  createBlock: (body: {
    title: string
    start_at: string
    end_at: string
    kind?: string
    note?: string
    task_id?: number | null
    force?: boolean
  }) => post<TimeBlock>('/blocks', body),
  updateBlock: (id: number, body: Partial<TimeBlock> & { force?: boolean }) =>
    patch<TimeBlock>(`/blocks/${id}`, body),
  deleteBlock: (id: number) => del<{ deleted: number }>(`/blocks/${id}`),
  finishBlock: (id: number) => post<TimeBlock>(`/blocks/${id}/done`),
  autoPlan: (body: {
    date?: string
    start?: string
    end?: string
    slot_min?: number
    horizon?: number
    skip_lunch?: boolean
    limit?: number
  }) => post<AutoPlanResult>('/blocks/auto-plan', body),
  clearAuto: (date = '') => post<{ deleted: number }>(`/blocks/clear-auto?date=${date}`),

  bulkParse: (text: string, useLlm = false) =>
    post<BulkParseResult>('/tasks/bulk-parse', { text, use_llm: useLlm }),
  bulkCreate: (
    items: {
      title: string
      domain: string
      priority: number
      due_date: string | null
      xp_reward: number
    }[],
    allowDuplicate = false,
  ) => post<BulkCreateResult>('/tasks/bulk', { items, allow_duplicate: allowDuplicate }),

  // ---------------- 知识库 / RAG ----------------
  knowledgeStats: () => get<KnowledgeStats>('/knowledge/stats'),
  embedderInfo: () => get<EmbedderInfo>('/knowledge/embedder'),
  documents: (q = '', docType = '') => {
    const qs = new URLSearchParams()
    if (q) qs.set('q', q)
    if (docType) qs.set('doc_type', docType)
    const s = qs.toString()
    return get<DocumentBrief[]>(`/knowledge/documents${s ? `?${s}` : ''}`)
  },
  document: (id: number) => get<KnowledgeDoc>(`/knowledge/documents/${id}`),
  createDocument: (body: {
    title: string
    content: string
    doc_type?: string
    tags?: string
    chunk_size?: number
    chunk_overlap?: number
    strategy?: string
    allow_duplicate?: boolean
  }) => post<KnowledgeDoc>('/knowledge/documents', body),
  updateDocument: (id: number, body: Record<string, unknown>) =>
    patch<KnowledgeDoc>(`/knowledge/documents/${id}`, body),
  deleteDocument: (id: number) => del<{ deleted: number }>(`/knowledge/documents/${id}`),
  documentChunks: (id: number) => get<DocChunk[]>(`/knowledge/documents/${id}/chunks`),
  previewChunks: (body: {
    content: string
    chunk_size: number
    chunk_overlap: number
    strategy: string
  }) => post<ChunkPreview>('/knowledge/preview-chunks', body),
  ragSearch: (query: string, limit = 4, useLlmRerank = false) =>
    post<RagTrace>('/knowledge/search', { query, limit, use_llm_rerank: useLlmRerank }),
  reindex: (body: { doc_id?: number | null; chunk_size?: number; chunk_overlap?: number; strategy?: string }) =>
    post<Record<string, number>>('/knowledge/reindex', body),
  evalCases: () => get<EvalCase[]>('/knowledge/eval/cases'),
  createEvalCase: (body: { query: string; expect_ids: number[]; note?: string }) =>
    post<EvalCase>('/knowledge/eval/cases', body),
  deleteEvalCase: (id: number) => del<{ deleted: number }>(`/knowledge/eval/cases/${id}`),
  runEval: (k = 3, useLlmRerank = false, withBaseline = true) =>
    post<EvalResult>('/knowledge/eval/run', { k, use_llm_rerank: useLlmRerank, with_baseline: withBaseline }),
  // 忠实度：评「答得实不实」，和上面的 eval 评「找得准不准」是两件事
  checkFaith: (answer: string, citations: Record<string, unknown>[]) =>
    post<FaithReport>('/knowledge/faithfulness', { answer, citations }),
  faithRecent: (limit = 20) => get<FaithRecent>(`/knowledge/faithfulness/recent?limit=${limit}`),
  faithDetail: (messageId: number) =>
    get<{
      id: number
      conversation_id: number
      content: string
      citations: Record<string, unknown>[]
      faith: FaithReport | null
      score: number | null
    }>(`/knowledge/faithfulness/${messageId}`),

  // ---------------- 主动访谈 ----------------
  interviewGaps: (refresh = true) => get<InterviewGap[]>(`/interview/gaps?refresh=${refresh}`),
  refreshGaps: () =>
    post<{ created: number; refreshed: number; expired: number; total: number; pending: number }>(
      '/interview/refresh',
    ),
  answerGap: (id: number, key: string) =>
    post<GapAnswerResult>(`/interview/gaps/${id}/answer`, { key }),
  dismissGap: (id: number, days = 7) =>
    post<GapAnswerResult>(`/interview/gaps/${id}/dismiss?days=${days}`),
  gapHistory: (limit = 20) => get<InterviewGap[]>(`/interview/history?limit=${limit}`),
  interviewStats: () => get<InterviewStats>('/interview/stats'),

  // ---------------- What-if 沙盘 ----------------
  simBaseline: () => get<SimRates>('/simulate/baseline'),
  simRun: (body: {
    horizon_days: number
    extra_minutes_per_day: number
    extra_tasks_per_week: number
    habit_rate_target?: number | null
    focus_domain: string
  }) => post<SimResult>('/simulate/run', body),

  // ---------------- Agent 端到端评测台 ----------------
  // 和 knowledgeEval 的区别：那边评「检索找得准不准」，这里评「一句话进来路由/解析/工具选对没」
  agentEvalCases: () => get<AgentEvalCaseSet>('/evals/cases'),
  evalRun: (engine: 'auto' | 'rule' | 'llm' = 'auto', kinds?: string[]) =>
    post<AgentEvalRun>('/evals/run', { engine, kinds: kinds ?? null }),
  evalCompare: (withLlm = true) => get<AgentEvalCompare>(`/evals/compare?with_llm=${withLlm}`),

  // ---------------- 成本与降级看板 ----------------
  costSummary: (days = 7) => get<CostSummary>(`/cost/summary?days=${days}`),
  costRecent: (limit = 30) => get<CostRecentRow[]>(`/cost/recent?limit=${limit}`),

  // ---------------- 沙盘反向求解 ----------------
  simSolve: (body: { domain: string; target_score: number; horizon_days: number }) =>
    post<SimSolve>('/simulate/solve', body),
}
