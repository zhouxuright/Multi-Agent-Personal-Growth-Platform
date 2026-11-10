import { useEffect, useRef, useState } from 'react'
import { api } from '../api'
import type { Agent, AgentAction, ChatMessage, ChatStreamDone } from '../types'
import Markdown from './Markdown'
import ActionCard from './ActionCard'
import CitationList from './CitationList'
import { useToast } from './Toast'

// 首屏还没产生回答时用，和后端 followup.FALLBACK 保持一致。
// 一旦有过一轮回答，就全部换成后端按「本轮动作 + 数据缺口 + 引用」生成的追问。
const DEFAULT_SUGGESTIONS: Record<string, string[]> = {
  planner: ['为什么是这个顺序？', '只剩 2 小时怎么安排？', '帮我砍掉不重要的', '这些任务里哪些其实可以不做？'],
  coach: ['这个目标该怎么拆？', '我怎么检验自己学会了？', '最近学习效率为什么低？', '下一步最小的一步是什么？'],
  guardian: ['哪个习惯最容易断？', '怎么降低启动摩擦？', '精力不够怎么办？', '断了两天怎么接回来？'],
  banker: ['这个月怎么提高储蓄率？', '哪些支出该砍？', '怎么避免冲动消费？', '这笔钱花得值吗？'],
  reviewer: ['我这周最大的问题是什么？', '下周该做什么实验？', '我的瓶颈在哪？', '哪个目标其实该放弃？'],
}

export default function ChatPanel({
  agent,
  onActivity,
  compact = false,
  initialConversationId,
  initialQuestion,
}: {
  agent: Agent
  onActivity: () => void
  compact?: boolean
  initialConversationId?: number | null
  // 从总览页的追问按钮点进来时带一句现成的问题，加载完历史后自动发出去
  initialQuestion?: string | null
}) {
  const toast = useToast()
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [convId, setConvId] = useState<number | null>(initialConversationId ?? null)
  const [suggestions, setSuggestions] = useState<string[]>(DEFAULT_SUGGESTIONS[agent.code] || [])
  const [input, setInput] = useState('')
  const [sending, setSending] = useState(false)
  const [loading, setLoading] = useState(true)
  const [actions, setActions] = useState<Record<number, AgentAction[]>>({})
  const [noteFor, setNoteFor] = useState<number | null>(null)
  const [note, setNote] = useState('')
  const [fbBusy, setFbBusy] = useState<number | null>(null)
  // 流式过程中的临时气泡：正文边到边渲染，`status` 是服务端推来的进度一句话
  const [live, setLive] = useState<{ text: string; status: string; actions: AgentAction[] } | null>(
    null,
  )
  const abortRef = useRef<(() => void) | null>(null)
  const endRef = useRef<HTMLDivElement>(null)
  const listRef = useRef<HTMLDivElement>(null)
  const areaRef = useRef<HTMLTextAreaElement>(null)

  // 组件卸载 / 切 Agent 时掐断在途的流，否则 setState 会打到已卸载的组件上
  useEffect(() => () => abortRef.current?.(), [])

  useEffect(() => {
    let alive = true
    setLoading(true)
    setMessages([])
    setActions({})
    setConvId(initialConversationId ?? null)
    setSuggestions(DEFAULT_SUGGESTIONS[agent.code] || [])

    // 恢复最后一轮的追问按钮。不恢复的话，刷新一下页面按钮就变回静态默认文案，
    // 用户立刻发现「这些按钮跟对话没关系」——比不显示更糟。
    const restore = (msgs: ChatMessage[]) => {
      for (let i = msgs.length - 1; i >= 0; i--) {
        if (msgs[i].role !== 'assistant') continue
        const kept = msgs[i].followups ?? []
        if (kept.length) setSuggestions(kept)
        return
      }
    }

    const load = async () => {
      if (initialConversationId) {
        const full = await api.conversation(initialConversationId)
        if (!alive) return
        setConvId(full.id)
        setMessages(full.messages)
        restore(full.messages)
        return
      }
      const list = await api.conversations(agent.code, 1)
      if (!alive || list.length === 0) return
      const full = await api.conversation(list[0].id)
      if (!alive) return
      setConvId(full.id)
      setMessages(full.messages)
      restore(full.messages)
    }

    load()
      .catch(() => {})
      .finally(() => {
        if (alive) setLoading(false)
      })
    return () => {
      alive = false
    }
  }, [agent.code, initialConversationId])

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [messages, sending])

  // 流式时正文一直在长，得跟着滚，否则长回答会溢出到屏幕外。
  // 用默认行为而不是 smooth：每十几毫秒触发一次平滑滚动会互相打断，看起来像在抖。
  // 用户自己往上翻看上文时不抢滚动条，否则根本翻不上去。
  useEffect(() => {
    if (!live?.text) return
    const el = listRef.current
    if (!el) return
    if (el.scrollHeight - el.scrollTop - el.clientHeight > 120) return
    endRef.current?.scrollIntoView({ block: 'end' })
  }, [live?.text])

  // 追问按钮点进来：等历史加载完再发，否则新消息会插到旧消息前面。
  // firedRef 防重发——effect 会因为 loading 变化再跑一次，不加标记会问两遍。
  const firedRef = useRef('')
  useEffect(() => {
    if (!initialQuestion || loading) return
    if (firedRef.current === initialQuestion) return
    firedRef.current = initialQuestion
    send(initialQuestion)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialQuestion, loading])

  async function send(text: string) {
    const content = text.trim()
    if (!content || sending) return
    setInput('')
    setSending(true)
    const temp: ChatMessage = {
      id: -Date.now(),
      role: 'user',
      content,
      engine: '',
      latency_ms: 0,
      feedback: null,
      feedback_note: '',
      created_at: new Date().toISOString(),
    }
    setMessages((prev) => [...prev, temp])
    setLive({ text: '', status: '正在读你的记录', actions: [] })

    let acc = ''
    const acts: AgentAction[] = []
    // 用容器接 done，不用裸变量：回调里的赋值 TS 不追踪，收窄会退化成 never
    const got: { done: ChatStreamDone | null } = { done: null }

    try {
      const { promise, abort } = api.chatStream(agent.code, content, convId, {
        onStart: (d) => setConvId(d.conversation_id),
        onStatus: (t) => setLive((p) => (p ? { ...p, status: t } : p)),
        onDelta: (t) => {
          // 增量片段必须自己累加：服务端只发新增的部分，不重发全文
          acc += t
          setLive((p) => (p ? { ...p, text: acc, status: '' } : p))
        },
        onAction: (a) => {
          acts.push(a)
          setLive((p) => (p ? { ...p, actions: [...acts] } : p))
        },
        onDone: (d) => {
          got.done = d
        },
      })
      abortRef.current = abort
      await promise

      const fin = got.done
      if (!fin) throw new Error('流意外结束，没有收到完整回答')
      setConvId(fin.conversation_id)
      setMessages((prev) => [...prev.filter((m) => m.id !== temp.id), temp, fin.message])
      if (fin.actions?.length) {
        setActions((prev) => ({ ...prev, [fin.message.id]: fin.actions }))
      }
      // 必须无条件覆盖。原来写的是「有值才更新」，一旦某轮返回空，
      // 页面上留着的是上一轮的追问——那正是要消灭的「点了答非所问」的假按钮。
      setSuggestions(fin.suggestions ?? [])
      onActivity()
    } catch (e: any) {
      // 已经吐出来的字不回滚，删掉会让用户看着正文凭空消失
      if (!acc) {
        setMessages((prev) => prev.filter((m) => m.id !== temp.id))
        setInput(content)
      }
      toast(e?.name === 'AbortError' ? '已停止生成' : e.message || '发送失败', 'err')
    } finally {
      abortRef.current = null
      setLive(null)
      setSending(false)
    }
  }

  async function newChat() {
    setConvId(null)
    setMessages([])
    setActions({})
    setNoteFor(null)
    setLive(null)
    setSuggestions(DEFAULT_SUGGESTIONS[agent.code] || [])
    toast('已开启新对话', 'ok')
  }

  async function rate(m: ChatMessage, value: number, noteText = '') {
    setFbBusy(m.id)
    try {
      const res = await api.feedback(m.id, value, noteText)
      setMessages((prev) =>
        prev.map((x) =>
          x.id === m.id
            ? { ...x, feedback: res.message.feedback, feedback_note: res.message.feedback_note }
            : x,
        ),
      )
      setNoteFor(null)
      setNote('')
      if (value === 1) toast('已标记有用', 'ok')
      else if (value === -1)
        toast(
          res.memory_id ? '已记录，这条纠正会写进它的长期记忆' : '已记录，谢谢你的反馈',
          'ok',
        )
      else toast('已取消评价', 'ok')
      onActivity()
    } catch (e: any) {
      toast(e.message || '反馈失败', 'err')
    } finally {
      setFbBusy(null)
    }
  }

  return (
    <div className={`chat-wrap ${compact ? 'compact' : ''}`}>
      {!compact && (
        <div className="chat-toolbar">
          <span className="tiny dim">
            {convId ? `会话 #${convId}` : '新对话'} · 自动携带你的实时数据与记忆
          </span>
          <button className="btn btn-ghost btn-xs" onClick={newChat}>
            ＋ 新对话
          </button>
        </div>
      )}

      <div className="chat-list" ref={listRef}>
        {loading && (
          <div className="chat-empty">
            <span className="spin" />
          </div>
        )}

        {!loading && messages.length === 0 && (
          <div className="chat-empty">
            <div className="chat-empty-ico">{agent.emoji}</div>
            <div className="small" style={{ color: '#c3c7d6' }}>
              {agent.name} 已就绪
            </div>
            <div className="tiny dim mt-4" style={{ maxWidth: 280, lineHeight: 1.7 }}>
              它会读取你的任务、习惯、日志和过往记忆来回答，而不是泛泛而谈。
            </div>
            <div className="chat-caps mt-12">
              <span>能直接帮你做</span>
              <b>建任务</b>
              <b>改截止日</b>
              <b>打卡</b>
              <b>写日志</b>
              <b>记住约束</b>
              <b>转交同事</b>
            </div>
          </div>
        )}

        {messages.map((m) => (
          <div key={m.id} className={`msg ${m.role}`}>
            {m.role === 'assistant' && <div className="msg-ava">{agent.emoji}</div>}
            <div className="msg-body">
              <div className={`msg-bubble ${m.role}`}>
                {m.role === 'assistant' ? <Markdown text={m.content} /> : m.content}
              </div>
              {m.role === 'assistant' && actions[m.id]?.length > 0 && (
                <div className="act-list">
                  {actions[m.id].map((a) => (
                    <ActionCard key={`${a.run_id}-${a.index}`} action={a} onChanged={onActivity} />
                  ))}
                </div>
              )}
              {m.role === 'assistant' && (m.citations?.length ?? 0) > 0 && (
                <CitationList items={m.citations!} />
              )}
              {m.role === 'assistant' && m.engine && (
                <div className="msg-meta">
                  {m.engine === 'llm' ? 'LLM' : '规则引擎'}
                  {m.latency_ms ? ` · ${(m.latency_ms / 1000).toFixed(1)}s` : ''}
                </div>
              )}
              {m.role === 'assistant' && m.id > 0 && (
                <div className="fb-bar">
                  <button
                    className={`fb-btn ${m.feedback === 1 ? 'on up' : ''}`}
                    disabled={fbBusy === m.id}
                    title={m.feedback === 1 ? '取消「有用」' : '这条有用'}
                    onClick={() => rate(m, m.feedback === 1 ? 0 : 1)}
                  >
                    👍
                  </button>
                  <button
                    className={`fb-btn ${m.feedback === -1 ? 'on down' : ''}`}
                    disabled={fbBusy === m.id}
                    title={m.feedback === -1 ? '取消「没用」' : '这条没用'}
                    onClick={() => {
                      if (m.feedback === -1) rate(m, 0)
                      else {
                        setNoteFor(noteFor === m.id ? null : m.id)
                        setNote('')
                      }
                    }}
                  >
                    👎
                  </button>
                  {m.feedback === 1 && <span className="fb-hint up">已采纳</span>}
                  {m.feedback === -1 && (
                    <span className="fb-hint down">已反馈，会据此改进</span>
                  )}
                  {noteFor === m.id && m.feedback !== -1 && (
                    <div className="fb-box">
                      <input
                        autoFocus
                        value={note}
                        maxLength={200}
                        placeholder="哪里不对？一句话告诉我（可留空）"
                        onChange={(e) => setNote(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter') {
                            e.preventDefault()
                            rate(m, -1, note)
                          }
                          if (e.key === 'Escape') setNoteFor(null)
                        }}
                      />
                      <button className="btn btn-primary btn-xs" onClick={() => rate(m, -1, note)}>
                        提交
                      </button>
                      <button className="btn btn-ghost btn-xs" onClick={() => setNoteFor(null)}>
                        取消
                      </button>
                    </div>
                  )}
                </div>
              )}
            </div>
          </div>
        ))}

        {sending && (
          <div className="msg assistant">
            <div className="msg-ava">{agent.emoji}</div>
            <div className="msg-body">
              <div className={`msg-bubble assistant ${live?.text ? 'streaming' : 'typing'}`}>
                {live?.text ? (
                  <>
                    <Markdown text={live.text} />
                    <span className="caret" />
                  </>
                ) : (
                  <>
                    <span className="dotpulse" />
                    <span className="dotpulse" />
                    <span className="dotpulse" />
                    <span className="tiny dim" style={{ marginLeft: 6 }}>
                      {live?.status || '正在读取你的数据…'}
                    </span>
                  </>
                )}
              </div>
              {live && live.actions.length > 0 && (
                <div className="act-list">
                  {live.actions.map((a, i) => (
                    <ActionCard key={`live-${i}`} action={a} onChanged={onActivity} />
                  ))}
                </div>
              )}
              <div className="msg-meta">
                {live?.status && live.text ? `${live.status} · ` : ''}
                <button className="link-stop" onClick={() => abortRef.current?.()}>
                  停止生成
                </button>
              </div>
            </div>
          </div>
        )}
        <div ref={endRef} />
      </div>

      {suggestions.length > 0 && !sending && (
        <div className="chat-chips">
          {suggestions.map((s) => (
            <button key={s} className="chip" onClick={() => send(s)}>
              {s}
            </button>
          ))}
        </div>
      )}

      <div className="chat-input">
        <textarea
          ref={areaRef}
          rows={1}
          placeholder={`问问 ${agent.name}…（Enter 发送，Shift+Enter 换行）`}
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault()
              send(input)
            }
          }}
        />
        <button className="btn btn-primary btn-sm" onClick={() => send(input)} disabled={sending || !input.trim()}>
          {sending ? <span className="spin" /> : '发送'}
        </button>
      </div>
    </div>
  )
}
