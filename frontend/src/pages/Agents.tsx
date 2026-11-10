import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import type { Agent, AgentAction, AgentRun, Memory, Quality, ToolSpec } from '../types'
import { Drawer } from '../components/ui'
import ChatPanel from '../components/ChatPanel'
import ActionCard from '../components/ActionCard'
import AutomationPanel from '../components/AutomationPanel'
import DebatePanel from '../components/DebatePanel'
import MemoryHealthPanel from '../components/MemoryHealthPanel'
import MemoryChains from '../components/MemoryChains'
import ReflectionPanel from '../components/ReflectionPanel'
import TeamPanel from '../components/TeamPanel'
import TriggerPanel from '../components/TriggerPanel'
import Markdown from '../components/Markdown'
import { useToast } from '../components/Toast'
import { fmtTime } from '../utils'

const TRIGGER_LABEL: Record<string, string> = {
  manual: '手动唤醒',
  handoff: '同事转交',
  'task.completed': '任务完成事件',
  'habit.checkin': '习惯打卡事件',
  'goal.created': '目标创建事件',
  'journal.created': '日志提交事件',
}

const KIND_LABEL: Record<string, string> = {
  fact: '事实',
  insight: '洞察',
  correction: '纠错',
}

type Tab = 'chat' | 'memory' | 'runs' | 'reflect'

function runActions(r: AgentRun): AgentAction[] {
  const raw = (r.actions as Record<string, unknown> | null)?.tool_calls
  return Array.isArray(raw) ? (raw as AgentAction[]) : []
}

export default function Agents({
  agents,
  refresh,
  focus,
  onFocusConsumed,
}: {
  agents: Agent[]
  refresh: () => void
  focus?: { agentCode: string; conversationId: number } | null
  onFocusConsumed?: () => void
}) {
  const toast = useToast()
  const [active, setActive] = useState<Agent | null>(null)
  const [tab, setTab] = useState<Tab>('chat')
  const [memories, setMemories] = useState<Memory[]>([])
  const [runs, setRuns] = useState<AgentRun[]>([])
  const [expandedRun, setExpandedRun] = useState<number | null>(null)
  const [tools, setTools] = useState<ToolSpec[]>([])
  const [quality, setQuality] = useState<Record<string, Quality>>({})
  const [focusConvId, setFocusConvId] = useState<number | null>(null)
  const [memOpen, setMemOpen] = useState(false)
  const [memText, setMemText] = useState('')
  const [memScope, setMemScope] = useState<'agent' | 'global'>('agent')
  const [memBusy, setMemBusy] = useState(false)

  const loadQuality = useCallback(() => {
    api
      .quality()
      .then((rows) => setQuality(Object.fromEntries(rows.map((q) => [q.agent_code, q]))))
      .catch(() => setQuality({}))
  }, [])

  const loadMemories = useCallback(async (code: string) => {
    try {
      setMemories(await api.agentMemories(code, 60))
    } catch {
      setMemories([])
    }
  }, [])

  useEffect(() => {
    api.tools().then(setTools).catch(() => setTools([]))
    loadQuality()
  }, [loadQuality])

  useEffect(() => {
    if (!active) return
    setTab('chat')
    setExpandedRun(null)
    setMemOpen(false)
    setMemText('')
    setMemScope('agent')
    loadMemories(active.code)
    api
      .agentRuns(active.code, 8)
      .then(setRuns)
      .catch(() => setRuns([]))
  }, [active, loadMemories])

  // Handoff 卡片点了「打开对方会话」→ 直接展开对应 Agent 并跳到那条会话
  useEffect(() => {
    if (!focus) return
    const target = agents.find((a) => a.code === focus.agentCode)
    if (target) {
      setFocusConvId(focus.conversationId)
      setActive(target)
    }
    onFocusConsumed?.()
  }, [focus, agents, onFocusConsumed])

  async function addMemory() {
    if (!active) return
    const content = memText.trim()
    if (content.length < 2) {
      toast('至少写两个字', 'err')
      return
    }
    setMemBusy(true)
    try {
      await api.createMemory({
        content,
        agent_code: memScope === 'global' ? '' : active.code,
        scope: memScope,
        importance: memScope === 'global' ? 0.9 : 0.7,
      })
      toast(
        memScope === 'global' ? '已写入全局约束，5 个 Agent 都会遵守' : '已写入私有记忆',
        'ok',
      )
      setMemText('')
      setMemOpen(false)
      loadMemories(active.code)
      refresh()
    } catch (e: any) {
      toast(e.message || '保存失败', 'err')
    } finally {
      setMemBusy(false)
    }
  }

  async function toggleScope(m: Memory) {
    const next = m.scope === 'global' ? 'agent' : 'global'
    try {
      await api.updateMemory(m.id, { scope: next })
      toast(next === 'global' ? '已升级为全局约束' : '已改为仅本 Agent 可见', 'ok')
      if (active) loadMemories(active.code)
    } catch (e: any) {
      toast(e.message || '修改失败', 'err')
    }
  }

  async function removeMemory(m: Memory) {
    try {
      await api.deleteMemory(m.id)
      toast('已遗忘这条记忆', 'ok')
      setMemories((prev) => prev.filter((x) => x.id !== m.id))
    } catch (e: any) {
      toast(e.message || '删除失败', 'err')
    }
  }

  const globals = memories.filter((m) => m.scope === 'global')
  const own = memories.filter((m) => m.scope !== 'global')
  const rated = agents.filter((a) => (quality[a.code]?.rated || 0) > 0)

  return (
    <>
      <div className="grid grid-3">
        {agents.map((a) => {
          const q = quality[a.code]
          return (
            <div
              key={a.code}
              className="agent-card"
              style={{ ['--agent-glow' as string]: `${a.color}2e` }}
              onClick={() => {
                setFocusConvId(null)
                setActive(a)
              }}
            >
              <div className="flex items-center justify-between">
                <div className="agent-ava">{a.emoji}</div>
                <span className="tag tag-soft">
                  <span className="dot" style={{ background: a.color, marginRight: 0 }} />
                  {a.enabled ? '在线' : '休眠'}
                </span>
              </div>
              <div>
                <div className="agent-name">{a.name}</div>
                <div className="agent-role">{a.role}</div>
              </div>
              <div className="agent-desc">{a.description}</div>
              <div className="agent-foot">
                <span>累计执行 {a.total_runs} 次</span>
                {q && q.rated > 0 ? (
                  <span style={{ color: a.color }}>采纳率 {Math.round(q.adoption_rate * 100)}%</span>
                ) : (
                  <span className="dim">对话 →</span>
                )}
              </div>
            </div>
          )
        })}
      </div>

      <TeamPanel onActivity={refresh} />

      <div className="card mt-16">
        <div className="card-head">
          <div>
            <div className="card-title">协作机制说明</div>
            <div className="card-desc">这不是 5 个独立聊天机器人，而是一条事件驱动的流水线</div>
          </div>
        </div>
        <div className="grid grid-3" style={{ gap: 12 }}>
          {[
            {
              t: '① 事件触发',
              d: '你完成任务、打卡、写日志时，系统发布领域事件（如 task.completed）。',
            },
            {
              t: '② 订阅响应',
              d: '订阅该事件的 Agent 自动被唤醒，读取最新数据快照生成反馈，全程无需你手动召唤。',
            },
            {
              t: '③ 记忆沉淀',
              d: '每次推理与对话都会提炼结论写入长期记忆，下次回答自动带上历史上下文。',
            },
            {
              t: '④ 全局约束',
              d: '「膝盖有伤不能跑步」这类硬约束设为 global 后，守夜发现的限制，阿序排计划时会自动避开。',
            },
            {
              t: '⑤ 转交协作',
              d: '问题超出职责时，Agent 会带着原因转交给更合适的同事，对方立刻接手并留下新会话。',
            },
            {
              t: '⑥ 反馈闭环',
              d: '每条回复都能点赞或点踩；差评会把「哪里不对」写进它的记忆，下一轮自动规避。',
            },
          ].map((x) => (
            <div
              key={x.t}
              style={{
                padding: 14,
                borderRadius: 12,
                background: 'rgba(255,255,255,0.028)',
                border: '1px solid rgba(255,255,255,0.06)',
              }}
            >
              <div className="bold small" style={{ marginBottom: 4 }}>
                {x.t}
              </div>
              <div className="tiny muted" style={{ lineHeight: 1.7 }}>
                {x.d}
              </div>
            </div>
          ))}
        </div>
      </div>

      <div className="card mt-16">
        <div className="card-head">
          <div>
            <div className="card-title">Agent 能直接动手</div>
            <div className="card-desc">
              不只是给建议：对话里说「帮我建个任务」「跑步挪到周六」，它会真的改数据，每次改动都可撤销
            </div>
          </div>
          <span className="tag tag-soft">{tools.length} 个动作</span>
        </div>
        <div className="tool-grid mt-16">
          {tools.map((t) => (
            <div key={t.name} className="tool-chip" title={t.description}>
              <span className="tool-dot" data-risk={t.risk} />
              <span className="tool-label">{t.label}</span>
              <span className="tool-name">{t.name}</span>
            </div>
          ))}
        </div>
      </div>

      <AutomationPanel onActivity={refresh} />

      <TriggerPanel onActivity={refresh} />

      <div className="card mt-16">
        <div className="card-head">
          <div>
            <div className="card-title">谁的建议真被用上了</div>
            <div className="card-desc">
              采纳率 = 好评 ÷ 已评价条数。差评时写下的原因会直接进该 Agent 的长期记忆，形成纠错闭环。
            </div>
          </div>
          <span className="tag tag-soft">{rated.length ? `${rated.length} 位有评价` : '暂无评价'}</span>
        </div>
        {rated.length === 0 && (
          <div className="mem-empty mt-16">
            还没有任何评价。随便打开一个 Agent 聊一句，在回复下面点一次 👍 或 👎，这里就会开始有数字；
            点 👎 时写下的原因会直接变成它的记忆。
          </div>
        )}
        <div className="q-grid mt-16">
          {agents.map((a) => {
            const q = quality[a.code]
            const pct = Math.round((q?.adoption_rate || 0) * 100)
            return (
              <div key={a.code} className="q-item">
                <div className="q-top">
                  <span className="q-ava" style={{ background: `${a.color}22`, color: a.color }}>
                    {a.emoji}
                  </span>
                  <span className="q-name">{a.name}</span>
                  <span className="q-pct" style={{ color: q && q.rated > 0 ? a.color : '#8b90a6' }}>
                    {q && q.rated > 0 ? `${pct}%` : '—'}
                  </span>
                </div>
                <div className="q-bar">
                  <span
                    style={{
                      width: `${q && q.rated > 0 ? Math.max(pct, 2) : 0}%`,
                      background: a.color,
                    }}
                  />
                </div>
                <div className="tiny dim q-foot">
                  {q && q.rated > 0
                    ? `好评 ${q.positive} · 差评 ${q.negative} · 共 ${q.total_replies} 条回复`
                    : `${q?.total_replies || 0} 条回复，还没被评价过`}
                </div>
              </div>
            )
          })}
        </div>
      </div>

      <DebatePanel onActivity={refresh} />

      <Drawer open={!!active} onClose={() => setActive(null)}>
        {active && (
          <>
            <div className="drawer-head">
              <div className="agent-ava" style={{ background: `${active.color}22` }}>
                {active.emoji}
              </div>
              <div style={{ flex: 1, minWidth: 0 }}>
                <div className="agent-name">{active.name}</div>
                <div className="agent-role">
                  {active.role} · 累计执行 {active.total_runs} 次
                  {quality[active.code]?.rated
                    ? ` · 采纳率 ${Math.round(quality[active.code].adoption_rate * 100)}%`
                    : ''}
                </div>
              </div>
              <button className="btn btn-ghost btn-xs" onClick={() => setActive(null)}>
                ✕
              </button>
            </div>

            <div className="drawer-tabs">
              <button className={tab === 'chat' ? 'on' : ''} onClick={() => setTab('chat')}>
                对话
              </button>
              <button className={tab === 'memory' ? 'on' : ''} onClick={() => setTab('memory')}>
                长期记忆 {memories.length}
              </button>
              <button className={tab === 'runs' ? 'on' : ''} onClick={() => setTab('runs')}>
                执行记录 {runs.length}
              </button>
              <button className={tab === 'reflect' ? 'on' : ''} onClick={() => setTab('reflect')}>
                自我反思
              </button>
            </div>

            <div className={`drawer-body ${tab === 'chat' ? 'chat-body' : ''}`}>
              {tab === 'chat' && (
                <ChatPanel
                  agent={active}
                  onActivity={() => {
                    refresh()
                    loadQuality()
                  }}
                  initialConversationId={focusConvId}
                />
              )}

              {tab === 'memory' && (
                <div>
                  <div className="mem-intro">
                    记忆分两层：<b>全局约束</b>所有 Agent 共享（如身体禁忌），
                    <b>私有记忆</b>只有它自己知道。对话里说「记住：…」也会自动落到这里。
                  </div>

                  <MemoryChains />

                  <MemoryHealthPanel onChanged={() => active && loadMemories(active.code)} />

                  <div className="mem-actions">
                    <button
                      className="btn btn-sm"
                      onClick={() => {
                        setMemOpen((v) => !v)
                        setMemScope('agent')
                      }}
                    >
                      {memOpen ? '收起' : '＋ 新增记忆'}
                    </button>
                  </div>

                  {memOpen && (
                    <div className="mem-form">
                      <textarea
                        rows={2}
                        value={memText}
                        maxLength={500}
                        placeholder="例如：每周三晚上有课，不要排任务"
                        onChange={(e) => setMemText(e.target.value)}
                      />
                      <div className="mem-form-foot">
                        <div className="seg">
                          <button
                            className={memScope === 'agent' ? 'on' : ''}
                            onClick={() => setMemScope('agent')}
                          >
                            仅 {active.name} 可见
                          </button>
                          <button
                            className={memScope === 'global' ? 'on' : ''}
                            onClick={() => setMemScope('global')}
                          >
                            全局约束
                          </button>
                        </div>
                        <button className="btn btn-primary btn-sm" onClick={addMemory} disabled={memBusy}>
                          {memBusy ? <span className="spin" /> : '保存'}
                        </button>
                      </div>
                    </div>
                  )}

                  <div className="mem-group">
                    <span className="mem-group-ico">◈</span>
                    全局约束
                    <span className="tag tag-soft">{globals.length}</span>
                  </div>
                  {globals.length === 0 ? (
                    <div className="mem-empty">
                      还没有全局约束。在对话里说「记住：我膝盖有伤不能跑步」，
                      它会被所有 5 个 Agent 读到。
                    </div>
                  ) : (
                    globals.map((m) => (
                      <MemoryRow
                        key={m.id}
                        memory={m}
                        onToggle={toggleScope}
                        onDelete={removeMemory}
                      />
                    ))
                  )}

                  <div className="mem-group">
                    <span className="mem-group-ico">◇</span>
                    私有记忆
                    <span className="tag tag-soft">{own.length}</span>
                  </div>
                  {own.length === 0 && (
                    <div className="empty">
                      <span className="empty-ico">◇</span>
                      还没有私有记忆，聊一次就会产生
                    </div>
                  )}
                  {own.map((m) => (
                    <MemoryRow key={m.id} memory={m} onToggle={toggleScope} onDelete={removeMemory} />
                  ))}
                </div>
              )}

              {tab === 'reflect' && (
                <ReflectionPanel
                  agentCode={active.code}
                  agentName={active.name}
                  onActivity={refresh}
                />
              )}

              {tab === 'runs' && (
                <div>
                  {runs.length === 0 && <div className="empty">暂无执行记录</div>}
                  {runs.map((r) => (
                    <div key={r.id} className="mb-12">
                      <div
                        className="row"
                        style={{ padding: '9px 8px', cursor: 'pointer' }}
                        onClick={() => setExpandedRun(expandedRun === r.id ? null : r.id)}
                      >
                        <div className="row-main">
                          <div className="small truncate" style={{ color: '#c3c7d6' }}>
                            {r.input_summary || '（无输入）'}
                          </div>
                          <div className="tiny dim">
                            {fmtTime(r.created_at)} ·{' '}
                            {TRIGGER_LABEL[r.trigger_event] || r.trigger_event} ·{' '}
                            {r.engine === 'llm' ? 'LLM' : '规则'}
                          </div>
                        </div>
                        {runActions(r).length > 0 && (
                          <span className="tag tag-soft" style={{ flexShrink: 0 }}>
                            执行 {runActions(r).length}
                          </span>
                        )}
                        <span className="tiny dim">{expandedRun === r.id ? '收起' : '展开'}</span>
                      </div>
                      {expandedRun === r.id && (
                        <div
                          style={{
                            padding: 14,
                            borderRadius: 10,
                            background: 'rgba(255,255,255,0.03)',
                            border: '1px solid rgba(255,255,255,0.06)',
                            marginTop: 4,
                          }}
                        >
                          <Markdown text={r.output_text} />
                          {runActions(r).length > 0 && (
                            <div className="act-list mt-12">
                              {runActions(r).map((a) => (
                                <ActionCard key={`${r.id}-${a.index}`} action={a} onChanged={refresh} />
                              ))}
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          </>
        )}
      </Drawer>
    </>
  )
}

function MemoryRow({
  memory,
  onToggle,
  onDelete,
}: {
  memory: Memory
  onToggle: (m: Memory) => void
  onDelete: (m: Memory) => void
}) {
  const isGlobal = memory.scope === 'global'
  return (
    <div className="mem-item">
      <div className="mem-main">
        <div className="mem-text">{memory.content}</div>
        <div className="mem-meta">
          <span className="tag tag-soft">{KIND_LABEL[memory.kind] || memory.kind}</span>
          <span className="tiny dim">
            {fmtTime(memory.created_at)} · 重要度 {memory.importance.toFixed(2)}
            {memory.last_used_at ? ` · 最近使用 ${fmtTime(memory.last_used_at)}` : ' · 尚未被用过'}
          </span>
        </div>
      </div>
      <div className="mem-ops">
        <button
          className="btn btn-ghost btn-xs"
          title={isGlobal ? '改为仅本 Agent 可见' : '升级为所有 Agent 共享的约束'}
          onClick={() => onToggle(memory)}
        >
          {isGlobal ? '降为私有' : '设为全局'}
        </button>
        <button className="btn btn-ghost btn-xs mem-del" onClick={() => onDelete(memory)}>
          遗忘
        </button>
      </div>
    </div>
  )
}
