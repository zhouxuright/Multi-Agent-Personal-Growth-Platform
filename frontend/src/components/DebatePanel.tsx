import { useEffect, useState } from 'react'
import { api } from '../api'
import type { Debate } from '../types'
import Markdown from './Markdown'
import { useToast } from './Toast'
import { fmtTime } from '../utils'

const PRESETS = [
  '今天的任务优先级排序是否合理？',
  '我最近是不是在低效努力？',
  '健康和产出该怎么平衡？',
]

export default function DebatePanel({ onActivity }: { onActivity?: () => void }) {
  const toast = useToast()
  const [topic, setTopic] = useState('')
  const [history, setHistory] = useState<Debate[]>([])
  const [current, setCurrent] = useState<Debate | null>(null)
  const [running, setRunning] = useState(false)
  const [loading, setLoading] = useState(true)

  const loadHistory = async () => {
    try {
      const d = await api.debates(10)
      setHistory(d)
      if (!current && d.length > 0) setCurrent(d[0])
    } catch (e: any) {
      toast(e.message || '加载历史讨论失败', 'err')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    loadHistory()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const start = async (text?: string) => {
    const t = (text ?? topic).trim()
    if (running) return
    setRunning(true)
    try {
      const d = await api.createDebate(t || undefined)
      setHistory((prev) => [d, ...prev.filter((x) => x.id !== d.id)])
      setCurrent(d)
      setTopic('')
      toast('圆桌讨论完成', 'ok')
      onActivity?.()
    } catch (e: any) {
      toast(e.message || '讨论失败', 'err')
    } finally {
      setRunning(false)
    }
  }

  const remove = async (id: number) => {
    try {
      await api.deleteDebate(id)
      setHistory((prev) => prev.filter((x) => x.id !== id))
      if (current?.id === id) setCurrent(null)
    } catch (e: any) {
      toast(e.message || '删除失败', 'err')
    }
  }

  return (
    <div className="card mt-16">
      <div className="card-head">
        <div>
          <div className="card-title">
            Agent 圆桌 <span className="tag tag-soft">互评</span>
          </div>
          <div className="card-desc">
            规划师提案 → 复盘官用真实数据质疑 → 规划师回应 → 复盘官总结。四轮之后，结论比单个 Agent 更抗自我欺骗
          </div>
        </div>
      </div>

      <div className="debate-input">
        <input
          className="input"
          placeholder="输入一个议题，例如：这周该砍掉哪个目标？"
          value={topic}
          onChange={(e) => setTopic(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') start()
          }}
          disabled={running}
        />
        <button className="btn" onClick={() => start()} disabled={running}>
          {running ? '讨论中…' : '发起讨论'}
        </button>
      </div>

      <div className="debate-presets">
        {PRESETS.map((p) => (
          <button
            key={p}
            className="chip"
            disabled={running}
            onClick={() => {
              setTopic(p)
              start(p)
            }}
          >
            {p}
          </button>
        ))}
      </div>

      {history.length > 0 && (
        <div className="debate-history">
          <span className="tiny dim">历史：</span>
          {history.map((d) => (
            <button
              key={d.id}
              className={`debate-hist ${current?.id === d.id ? 'on' : ''}`}
              onClick={() => setCurrent(d)}
              title={d.topic}
            >
              {d.topic.length > 18 ? `${d.topic.slice(0, 18)}…` : d.topic}
            </button>
          ))}
        </div>
      )}

      {running && (
        <div className="debate-running">
          <span className="dotpulse">
            <i />
            <i />
            <i />
          </span>
          <span className="small muted">4 位发言正在生成，约需 5–10 秒…</span>
        </div>
      )}

      {!running && !current && !loading && (
        <div className="empty">
          <div className="empty-ico">⬢</div>
          <div className="bold mb-8">还没有圆桌记录</div>
          <div className="small muted">点上面的议题，或自己输入一个</div>
        </div>
      )}

      {!running && current && (
        <div className="debate-body">
          <div className="debate-meta">
            <span className="tag tag-soft">议题：{current.topic}</span>
            <span className="tiny dim">
              {current.rounds} 轮 · {fmtTime(current.created_at)}
            </span>
            <button className="btn btn-ghost btn-xs" onClick={() => remove(current.id)}>
              删除
            </button>
          </div>

          <div className="rounds">
            {(current.transcript ?? []).map((t) => (
              <div key={t.round} className="round" style={{ ['--rc' as string]: t.color }}>
                <div className="round-rail">
                  <span className="round-ava" style={{ background: `${t.color}22`, color: t.color }}>
                    {t.emoji}
                  </span>
                  <span className="round-line" />
                </div>
                <div className="round-main">
                  <div className="round-head">
                    <span className="bold small">{t.name}</span>
                    <span className="tiny dim">{t.role}</span>
                    <span className="round-no">第 {t.round} 轮</span>
                    <span className="tiny dim">{t.engine === 'llm' ? 'LLM' : '规则'}</span>
                  </div>
                  <div className="round-content">
                    <Markdown text={t.content} />
                  </div>
                </div>
              </div>
            ))}
          </div>

          {current.conclusion && (
            <div className="debate-conclusion">
              <div className="tiny dim mb-8">结论</div>
              <Markdown text={current.conclusion} />
            </div>
          )}
        </div>
      )}
    </div>
  )
}
