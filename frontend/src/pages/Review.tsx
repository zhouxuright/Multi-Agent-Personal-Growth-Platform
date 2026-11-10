import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import type { Agent, Insight, Journal } from '../types'
import Markdown from '../components/Markdown'
import ChatPanel from '../components/ChatPanel'
import DecisionTimeline from '../components/DecisionTimeline'
import { useToast } from '../components/Toast'
import { fmtTime } from '../utils'

const MOODS = ['😖', '😕', '😐', '🙂', '😄']

export default function Review({ refresh, agents }: { refresh: () => void; agents: Agent[] }) {
  const toast = useToast()
  const [journals, setJournals] = useState<Journal[]>([])
  const [insights, setInsights] = useState<Insight[]>([])
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [generating, setGenerating] = useState(false)
  const [latest, setLatest] = useState<Journal | null>(null)
  const [expanded, setExpanded] = useState<number | null>(null)
  const [reviewConvId, setReviewConvId] = useState<number | null>(null)

  const reviewer = agents.find((a) => a.code === 'reviewer')

  const [form, setForm] = useState({ title: '', content: '', mood: 3, energy: 3, tags: '' })

  const load = useCallback(async () => {
    try {
      const [j, i] = await Promise.all([api.journals(20), api.insights()])
      setJournals(j)
      setInsights(i)
    } catch (e: any) {
      toast(e.message || '加载失败', 'err')
    } finally {
      setLoading(false)
    }
  }, [toast])

  useEffect(() => {
    load()
  }, [load])

  async function submit() {
    if (!form.content.trim()) {
      toast('写点什么吧，哪怕只有三行', 'err')
      return
    }
    setSaving(true)
    try {
      const res = await api.createJournal(form)
      setLatest(res)
      setJournals((prev) => [res, ...prev])
      setForm({ title: '', content: '', mood: 3, energy: 3, tags: '' })
      toast('日志已记录 · +8 XP', 'ok')
      refresh()
    } catch (e: any) {
      toast(e.message || '保存失败', 'err')
    } finally {
      setSaving(false)
    }
  }

  async function generate() {
    setGenerating(true)
    try {
      const res = await api.generateInsight('weekly')
      setInsights((prev) => [res, ...prev])
      setReviewConvId(res.conversation_id ?? null)
      toast('复盘已生成，可以直接追问细节', 'ok')
      refresh()
    } catch (e: any) {
      toast(e.message || '生成失败', 'err')
    } finally {
      setGenerating(false)
    }
  }

  return (
    <>
      <div className="grid grid-main">
        <div className="card">
          <div className="card-head">
            <div>
              <div className="card-title">写一篇日志</div>
              <div className="card-desc">照见（复盘官）会在你提交后立即回应</div>
            </div>
          </div>

          <input
            placeholder="给今天起个标题（可选）"
            value={form.title}
            onChange={(e) => setForm({ ...form, title: e.target.value })}
            style={{ marginBottom: 10 }}
          />
          <textarea
            rows={6}
            placeholder="今天发生了什么？你当时是什么感受？不用组织语言，写下来就行。"
            value={form.content}
            onChange={(e) => setForm({ ...form, content: e.target.value })}
          />

          <div className="flex wrap gap-16 mt-12">
            <div>
              <div className="tiny muted mb-8">情绪</div>
              <div className="flex gap-6">
                {MOODS.map((m, i) => (
                  <button
                    key={i}
                    onClick={() => setForm({ ...form, mood: i + 1 })}
                    style={{
                      width: 32,
                      height: 32,
                      borderRadius: 9,
                      fontSize: 16,
                      opacity: form.mood === i + 1 ? 1 : 0.38,
                      background:
                        form.mood === i + 1 ? 'rgba(124,92,255,0.22)' : 'rgba(255,255,255,0.04)',
                      border:
                        form.mood === i + 1
                          ? '1px solid rgba(124,92,255,0.5)'
                          : '1px solid transparent',
                      transition: 'all .15s',
                    }}
                  >
                    {m}
                  </button>
                ))}
              </div>
            </div>
            <div style={{ flex: 1, minWidth: 180 }}>
              <div className="tiny muted mb-8">精力 {form.energy}/5</div>
              <input
                type="range"
                min={1}
                max={5}
                value={form.energy}
                onChange={(e) => setForm({ ...form, energy: Number(e.target.value) })}
                style={{ padding: 0, background: 'transparent', border: 'none', accentColor: '#7c5cff' }}
              />
            </div>
            <div style={{ flex: 1, minWidth: 160 }}>
              <div className="tiny muted mb-8">标签</div>
              <input
                placeholder="开发,运动"
                value={form.tags}
                onChange={(e) => setForm({ ...form, tags: e.target.value })}
              />
            </div>
          </div>

          <button
            className="btn btn-primary mt-16"
            style={{ width: '100%' }}
            onClick={submit}
            disabled={saving}
          >
            {saving ? <span className="spin" /> : '✎'} {saving ? '记录中…' : '提交日志'}
          </button>

          {latest?.ai_reply && (
            <div
              className="mt-16"
              style={{
                padding: 16,
                borderRadius: 12,
                background: 'rgba(244,114,182,0.06)',
                border: '1px solid rgba(244,114,182,0.18)',
              }}
            >
              <Markdown text={latest.ai_reply} />
            </div>
          )}
        </div>

        <div>
          <div className="card">
            <div className="card-head">
              <div>
                <div className="card-title">周报复盘</div>
                <div className="card-desc">
                  {reviewConvId ? '生成完毕，直接追问细节' : '把散落的数据压缩成洞察'}
                </div>
              </div>
            </div>
            <button
              className="btn btn-primary"
              style={{ width: '100%' }}
              onClick={generate}
              disabled={generating}
            >
              {generating ? <span className="spin" /> : '✧'}{' '}
              {generating ? '复盘中…' : reviewConvId ? '重新生成复盘' : '生成本周复盘'}
            </button>

            {reviewConvId && reviewer ? (
              <div className="review-chat">
                <ChatPanel
                  agent={reviewer}
                  onActivity={refresh}
                  compact
                  initialConversationId={reviewConvId}
                />
              </div>
            ) : (
              <div className="tiny dim mt-12" style={{ lineHeight: 1.7 }}>
                复盘官会读取你一周的任务完成率、习惯达成率、情绪与精力曲线，输出三个发现、一个瓶颈、一个可验证实验。生成后可以就任意一条继续追问。
              </div>
            )}
          </div>

          <div className="section-title">历史洞察</div>
          {loading && <div className="skeleton" style={{ height: 80 }} />}
          {!loading && insights.length === 0 && <div className="empty">还没有复盘记录</div>}
          {insights.slice(0, 4).map((ins) => (
            <div key={ins.id} className="card mb-12" style={{ padding: 16 }}>
              <div className="flex items-start justify-between gap-10">
                <div style={{ minWidth: 0 }}>
                  <div className="small bold truncate">{ins.title}</div>
                  <div className="tiny dim mt-4">{fmtTime(ins.created_at)}</div>
                </div>
                <div
                  style={{
                    fontSize: 17,
                    fontWeight: 720,
                    color: ins.score >= 70 ? '#34d399' : ins.score >= 45 ? '#fbbf24' : '#f87171',
                  }}
                >
                  {ins.score}
                </div>
              </div>
              <button
                className="btn btn-ghost btn-xs mt-8"
                onClick={() => setExpanded(expanded === ins.id ? null : ins.id)}
              >
                {expanded === ins.id ? '收起' : '展开全文'}
              </button>
              {expanded === ins.id && (
                <div className="mt-12" style={{ borderTop: '1px solid rgba(255,255,255,0.06)', paddingTop: 12 }}>
                  <Markdown text={ins.content} />
                </div>
              )}
            </div>
          ))}
        </div>
      </div>

      <div className="section-title">日志时间线</div>
      <div className="card" style={{ padding: 10 }}>
        {journals.length === 0 && <div className="empty">还没有日志</div>}
        {journals.slice(0, 10).map((j) => (
          <div
            key={j.id}
            className="row"
            style={{ alignItems: 'flex-start', cursor: 'pointer' }}
            onClick={() => setExpanded(expanded === -j.id ? null : -j.id)}
          >
            <div style={{ fontSize: 18, marginTop: 2 }}>{MOODS[j.mood - 1]}</div>
            <div className="row-main">
              <div className="row-title">{j.title || '无题'}</div>
              <div
                className="tiny muted mt-4"
                style={{
                  lineHeight: 1.7,
                  display: expanded === -j.id ? 'block' : '-webkit-box',
                  WebkitLineClamp: 1,
                  WebkitBoxOrient: 'vertical',
                  overflow: 'hidden',
                }}
              >
                {j.content}
              </div>
              {expanded === -j.id && j.ai_reply && (
                <div
                  className="mt-12"
                  style={{
                    padding: 12,
                    borderRadius: 10,
                    background: 'rgba(244,114,182,0.05)',
                    border: '1px solid rgba(244,114,182,0.14)',
                  }}
                >
                  <Markdown text={j.ai_reply} />
                </div>
              )}
            </div>
            <div className="tiny dim" style={{ flexShrink: 0 }}>
              {fmtTime(j.created_at)}
            </div>
          </div>
        ))}
      </div>

      <div className="section-title">系统决策日志</div>
      <DecisionTimeline />
    </>
  )
}
