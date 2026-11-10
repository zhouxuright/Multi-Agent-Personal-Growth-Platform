import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../api'
import type { Agent, ParsedTask, RouteResult } from '../types'
import { DOMAINS, PRIORITY_LABEL } from '../types'
import Markdown from './Markdown'
import { useToast } from './Toast'
import type { PageKey } from './Sidebar'

type Mode = 'idle' | 'asking' | 'answer' | 'parsing' | 'confirm'

const PAGES: { key: PageKey; label: string; icon: string; hint: string }[] = [
  { key: 'dashboard', label: '总览', icon: '◈', hint: '等级、雷达、活动流' },
  { key: 'agents', label: 'Agent 团队', icon: '⬢', hint: '对话、记忆、圆桌' },
  { key: 'goals', label: '目标与任务', icon: '◎', hint: '目标进度与待办' },
  { key: 'habits', label: '习惯引擎', icon: '◐', hint: '打卡与连续性' },
  { key: 'review', label: '日志与复盘', icon: '✧', hint: '写日志、生成周报' },
  { key: 'interview', label: '主动访谈', icon: '◔', hint: 'Agent 提问，点一下补缺口' },
  { key: 'simulate', label: '沙盘推演', icon: '⌁', hint: '正向外推 / 反向求解' },
  { key: 'eval', label: '行为评测', icon: '⊞', hint: '路由、解析、工具选择对不对' },
  { key: 'cost', label: '成本看板', icon: '◍', hint: '花费、降级率、延迟' },
  { key: 'knowledge', label: '知识库', icon: '▤', hint: '文档分块、检索调试、评测' },
  { key: 'backup', label: '数据备份', icon: '⛁', hint: '导出 JSON / Markdown' },
]

/** 与后端意图路由同构的轻量预览，仅用于输入时给出「预计交给谁」。 */
const GUESS: { code: string; words: string[] }[] = [
  { code: 'guardian', words: ['睡', '熬夜', '累', '精力', '运动', '跑', '健康', '体重', '头痛', '焦虑', '失眠', '饮食'] },
  { code: 'banker', words: ['钱', '花', '存', '预算', '账', '消费', '理财', '储蓄', '支出', '工资'] },
  { code: 'coach', words: ['学', '读书', '课程', '练习', '技能', '记不住', '考试', '专注', '拖延'] },
  { code: 'reviewer', words: ['复盘', '总结', '回顾', '这周', '最近', '反思', '记录', '情绪'] },
  { code: 'planner', words: ['安排', '计划', '任务', '优先', '今天', '明天', '时间', 'deadline', '进度'] },
]

function guessAgent(q: string): string | null {
  let best: string | null = null
  let bestN = 0
  for (const g of GUESS) {
    const n = g.words.filter((w) => q.includes(w)).length
    if (n > bestN) {
      bestN = n
      best = g.code
    }
  }
  return best
}

export default function CommandPalette({
  open,
  onClose,
  onNavigate,
  agents,
  onActivity,
}: {
  open: boolean
  onClose: () => void
  onNavigate: (p: PageKey) => void
  agents: Agent[]
  onActivity: () => void
}) {
  const [q, setQ] = useState('')
  const [mode, setMode] = useState<Mode>('idle')
  const [result, setResult] = useState<RouteResult | null>(null)
  const [parsed, setParsed] = useState<ParsedTask | null>(null)
  const [cursor, setCursor] = useState(0)
  const inputRef = useRef<HTMLInputElement>(null)
  const toast = useToast()

  const reset = useCallback(() => {
    setQ('')
    setMode('idle')
    setResult(null)
    setParsed(null)
    setCursor(0)
  }, [])

  useEffect(() => {
    if (!open) {
      reset()
      return
    }
    const t = setTimeout(() => inputRef.current?.focus(), 60)
    return () => clearTimeout(t)
  }, [open, reset])

  const guess = useMemo(() => guessAgent(q), [q])
  const guessAgentObj = agents.find((a) => a.code === guess) || null

  const pageHits = useMemo(() => {
    const k = q.replace(/^\//, '').trim().toLowerCase()
    if (!k) return PAGES
    return PAGES.filter(
      (p) => p.label.toLowerCase().includes(k) || p.key.includes(k) || p.hint.includes(k)
    )
  }, [q])

  const ask = useCallback(
    async (text: string) => {
      const msg = text.trim()
      if (!msg) return
      setMode('asking')
      try {
        const r = await api.route(msg)
        setResult(r)
        setMode('answer')
        onActivity()
      } catch (e: any) {
        toast(e.message || 'Agent 无响应', 'err')
        setMode('idle')
      }
    },
    [onActivity, toast]
  )

  const parse = useCallback(
    async (text: string) => {
      const msg = text.trim()
      if (!msg) return
      setMode('parsing')
      try {
        const p = await api.parseTask(msg)
        setParsed(p)
        setMode('confirm')
      } catch (e: any) {
        toast(e.message || '解析失败', 'err')
        setMode('idle')
      }
    },
    [toast]
  )

  const confirmCreate = useCallback(async () => {
    if (!parsed) return
    try {
      await api.createTask({
        title: parsed.title,
        domain: parsed.domain,
        priority: parsed.priority,
        due_date: parsed.due_date,
        xp_reward: parsed.xp_reward,
      })
      toast(`已创建任务：${parsed.title}`, 'ok')
      onActivity()
      onClose()
    } catch (e: any) {
      toast(e.message || '创建失败', 'err')
    }
  }, [parsed, toast, onActivity, onClose])

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') {
      e.preventDefault()
      onClose()
      return
    }
    if (mode === 'confirm' && e.key === 'Enter') {
      e.preventDefault()
      confirmCreate()
      return
    }
    if (mode === 'answer') {
      if (e.key === 'Backspace' && !q) {
        setMode('idle')
        setResult(null)
      }
      return
    }
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      setCursor((c) => Math.min(c + 1, pageHits.length - 1))
      return
    }
    if (e.key === 'ArrowUp') {
      e.preventDefault()
      setCursor((c) => Math.max(c - 1, 0))
      return
    }
    if (e.key === 'Enter') {
      e.preventDefault()
      const cmd = e.metaKey || e.ctrlKey
      if (!q.trim()) {
        if (pageHits[cursor]) {
          onNavigate(pageHits[cursor].key)
          onClose()
        }
        return
      }
      // Ctrl/⌘+Enter → 存为任务；纯 Enter → 问 Agent
      if (cmd) parse(q)
      else if (q.startsWith('/') && pageHits[cursor]) {
        onNavigate(pageHits[cursor].key)
        onClose()
      } else ask(q)
    }
  }

  if (!open) return null

  return (
    <div className="cmdk-mask" onClick={onClose}>
      <div className="cmdk" onClick={(e) => e.stopPropagation()}>
        <div className="cmdk-input-row">
          <span className="cmdk-ico">{mode === 'answer' ? '✦' : '⌘'}</span>
          <input
            ref={inputRef}
            className="cmdk-input"
            value={q}
            placeholder="问点什么，或输入 / 跳转页面…"
            onChange={(e) => {
              setQ(e.target.value)
              setCursor(0)
              if (mode !== 'idle') {
                setMode('idle')
                setResult(null)
                setParsed(null)
              }
            }}
            onKeyDown={onKeyDown}
          />
          {mode === 'asking' && <span className="dotpulse" />}
          <span className="cmdk-esc">ESC</span>
        </div>

        {mode === 'answer' && result && (
          <div className="cmdk-answer">
            <div className="cmdk-answer-head">
              <span
                className="cmdk-ava"
                style={{ background: `${result.color}22`, borderColor: `${result.color}55` }}
              >
                {result.emoji}
              </span>
              <div>
                <div className="bold" style={{ color: result.color }}>
                  {result.agent_name}
                </div>
                <div className="tiny dim">
                  {result.agent_role} · {result.reason} ·{' '}
                  {result.method === 'llm' ? '模型路由' : result.method === 'rule' ? '规则路由' : '默认'}
                </div>
              </div>
              <button
                className="btn btn-ghost btn-xs"
                style={{ marginLeft: 'auto' }}
                onClick={() => {
                  onNavigate('agents')
                  onClose()
                }}
              >
                在团队页继续 →
              </button>
            </div>
            <div className="cmdk-answer-body">
              <Markdown text={result.reply.content} />
            </div>
            <div className="cmdk-answer-foot">
              已保存到该 Agent 的对话记录 · 继续输入可提新问题
            </div>
          </div>
        )}

        {mode === 'confirm' && parsed && (
          <div className="cmdk-confirm">
            <div className="cmdk-confirm-title">解析结果</div>
            <div className="cmdk-fields">
              <div className="cmdk-field">
                <span className="k">标题</span>
                <span className="v">{parsed.title}</span>
              </div>
              <div className="cmdk-field">
                <span className="k">领域</span>
                <span className="v">{DOMAINS[parsed.domain]?.label || parsed.domain}</span>
              </div>
              <div className="cmdk-field">
                <span className="k">优先级</span>
                <span className="v">{PRIORITY_LABEL[parsed.priority] || `P${parsed.priority}`}</span>
              </div>
              <div className="cmdk-field">
                <span className="k">截止</span>
                <span className="v">{parsed.due_date || '未指定'}</span>
              </div>
              <div className="cmdk-field">
                <span className="k">奖励</span>
                <span className="v">+{parsed.xp_reward} XP</span>
              </div>
              <div className="cmdk-field">
                <span className="k">置信度</span>
                <span className="v">{Math.round(parsed.confidence * 100)}%</span>
              </div>
            </div>
            <div className="cmdk-confirm-actions">
              <button className="btn" onClick={confirmCreate}>
                创建任务（⏎）
              </button>
              <button className="btn btn-ghost" onClick={() => setMode('idle')}>
                返回修改
              </button>
            </div>
          </div>
        )}

        {(mode === 'idle' || mode === 'asking' || mode === 'parsing') && (
          <>
            {q.trim() && (
              <div className="cmdk-actions">
                <button
                  className="cmdk-action"
                  onClick={() => ask(q)}
                  disabled={mode !== 'idle'}
                >
                  <span className="cmdk-act-ico">✦</span>
                  <span className="cmdk-act-main">
                    <span className="cmdk-act-title">
                      问 Agent
                      {guessAgentObj && (
                        <span className="cmdk-guess" style={{ color: guessAgentObj.color }}>
                          {guessAgentObj.emoji} 预计 {guessAgentObj.name}
                        </span>
                      )}
                    </span>
                    <span className="cmdk-act-sub">自动判断该找谁，答案会存入对话记录</span>
                  </span>
                  <span className="cmdk-key">⏎</span>
                </button>
                <button
                  className="cmdk-action"
                  onClick={() => parse(q)}
                  disabled={mode !== 'idle'}
                >
                  <span className="cmdk-act-ico">◎</span>
                  <span className="cmdk-act-main">
                    <span className="cmdk-act-title">存为任务</span>
                    <span className="cmdk-act-sub">解析标题、领域、优先级与截止时间</span>
                  </span>
                  <span className="cmdk-key">⌘⏎</span>
                </button>
              </div>
            )}

            {(pageHits.length > 0 || !q.trim()) && (
              <div className="cmdk-list">
                <div className="cmdk-group">跳转</div>
                {pageHits.length === 0 && <div className="cmdk-empty">没有匹配的页面</div>}
                {pageHits.map((p, i) => (
                  <button
                    key={p.key}
                    className={`cmdk-item ${cursor === i && !q.trim() ? 'on' : ''}`}
                    onMouseEnter={() => setCursor(i)}
                    onClick={() => {
                      onNavigate(p.key)
                      onClose()
                    }}
                  >
                    <span className="cmdk-item-ico">{p.icon}</span>
                    <span className="cmdk-item-label">{p.label}</span>
                    <span className="cmdk-item-hint">{p.hint}</span>
                  </button>
                ))}
              </div>
            )}

            <div className="cmdk-foot">
              <span>
                <b>⏎</b> 执行
              </span>
              <span>
                <b>⌘⏎</b> 建任务
              </span>
              <span>
                <b>↑↓</b> 选择
              </span>
              <span>
                <b>ESC</b> 关闭
              </span>
            </div>
          </>
        )}
      </div>
    </div>
  )
}
