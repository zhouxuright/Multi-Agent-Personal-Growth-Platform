import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import type { Agent, InterviewGap, InterviewStats } from '../types'
import { useToast } from '../components/Toast'

const SEVERITY: Record<number, { label: string; cls: string }> = {
  3: { label: '紧急', cls: 'sev3' },
  2: { label: '重要', cls: 'sev2' },
  1: { label: '提示', cls: 'sev1' },
}

const KIND_LABEL: Record<string, string> = {
  goal_no_task: '目标没落地',
  habit_broken: '习惯断了',
  task_overdue: '任务逾期',
  no_journal: '记录断了',
  domain_idle: '方向停摆',
  mood_low: '情绪偏低',
  goal_risk: '目标风险',
  memory_empty: '还不了解你',
}

export default function InterviewPanel({
  agents,
  refresh,
}: {
  agents: Agent[]
  refresh: () => void
}) {
  const toast = useToast()
  const [gaps, setGaps] = useState<InterviewGap[]>([])
  const [stats, setStats] = useState<InterviewStats | null>(null)
  const [history, setHistory] = useState<InterviewGap[]>([])
  const [busy, setBusy] = useState<number | null>(null)
  const [loading, setLoading] = useState(true)

  const load = useCallback(
    async (doRefresh = false) => {
      try {
        if (doRefresh) await api.refreshGaps()
        const [g, s, h] = await Promise.all([
          api.interviewGaps(false),
          api.interviewStats(),
          api.gapHistory(12),
        ])
        setGaps(g)
        setStats(s)
        setHistory(h)
      } catch (e: any) {
        toast(e.message || '加载访谈失败', 'err')
      } finally {
        setLoading(false)
      }
    },
    [toast],
  )

  useEffect(() => {
    load(true)
  }, [load])

  const pick = async (gap: InterviewGap, key: string) => {
    setBusy(gap.id)
    try {
      const got = await api.answerGap(gap.id, key)
      toast(got.message, 'ok')
      await load(false)
      // 选项可能改了任务 / 目标 / XP，总览要跟着刷新
      refresh()
    } catch (e: any) {
      toast(e.message || '执行失败', 'err')
      // 409 说明已经被处理过（双击 / 多标签页），重新拉一遍就对上了
      load(false)
    } finally {
      setBusy(null)
    }
  }

  const snooze = async (gap: InterviewGap) => {
    setBusy(gap.id)
    try {
      const got = await api.dismissGap(gap.id, 7)
      toast(got.message, 'ok')
      await load(false)
    } catch (e: any) {
      toast(e.message || '操作失败', 'err')
      load(false)
    } finally {
      setBusy(null)
    }
  }

  const agentOf = (code: string) => agents.find((a) => a.code === code)

  return (
    <div className="iv">
      <div className="iv-hero">
        <div className="iv-hero-text">
          <div className="iv-hero-title">Agent 主动问你，而不是等你想起来说</div>
          <div className="iv-hero-sub">
            每个问题都来自一个真实的数据缺口，下面每个按钮都绑着一个写入动作——
            点一下这件事就闭环了。这是「主动」和「骚扰」的区别。
          </div>
        </div>
        <div className="iv-hero-stats">
          <div>
            <b>{stats?.pending ?? 0}</b>
            <span>待回答</span>
          </div>
          <div>
            <b>{stats?.answered ?? 0}</b>
            <span>已处理</span>
          </div>
          <div>
            <b>{Math.round((stats?.answer_rate ?? 0) * 100)}%</b>
            <span>回答率</span>
          </div>
          <div>
            <b>{stats?.detectors ?? 0}</b>
            <span>个探测器</span>
          </div>
        </div>
      </div>

      {loading && <div className="skeleton" style={{ height: 160 }} />}

      {!loading && gaps.length === 0 && (
        <div className="card empty">
          <div style={{ fontSize: 28 }}>✓</div>
          <div className="bold mt-8">当前没有需要问你的问题</div>
          <div className="small muted mt-4">
            8 个探测器都没发现缺口。等你有了新目标、断了习惯或者逾期堆积，这里会重新出现。
          </div>
        </div>
      )}

      <div className="iv-list">
        {gaps.map((g) => {
          const a = agentOf(g.agent_code)
          const sev = SEVERITY[g.severity] ?? SEVERITY[1]
          return (
            <div key={g.id} className={`iv-card ${sev.cls}`}>
              <div className="iv-card-head">
                <span
                  className="iv-agent"
                  style={{ background: `${a?.color ?? '#7c5cff'}1f`, color: a?.color ?? '#7c5cff' }}
                >
                  {a?.emoji ?? '✦'}
                </span>
                <div className="iv-card-title">
                  <div className="iv-q">{g.question}</div>
                  <div className="iv-meta">
                    <span className={`iv-sev ${sev.cls}`}>{sev.label}</span>
                    <span className="iv-kind">{KIND_LABEL[g.kind] ?? g.kind}</span>
                    <span className="muted">
                      {a?.name ?? g.agent_code} · {a?.role ?? ''}
                    </span>
                  </div>
                </div>
              </div>

              {/* 凭什么问。没有证据的问题就是打扰，所以这段必须显示 */}
              <div className="iv-why">{g.why}</div>

              <div className="iv-choices">
                {g.choices.map((c, i) => (
                  <button
                    key={c.key}
                    className={`iv-choice ${i === 0 ? 'primary' : ''}`}
                    disabled={busy === g.id}
                    onClick={() => pick(g, c.key)}
                  >
                    <span className="iv-choice-label">{c.label}</span>
                    {c.hint && <span className="iv-choice-hint">{c.hint}</span>}
                  </button>
                ))}
                <button className="iv-snooze" disabled={busy === g.id} onClick={() => snooze(g)}>
                  先放着
                </button>
              </div>
            </div>
          )
        })}
      </div>

      {history.length > 0 && (
        <div className="card mt-16">
          <div className="card-head">
            <div>
              <div className="card-title">处理记录</div>
              <div className="card-desc">你点过什么、结果是什么，都能回看</div>
            </div>
          </div>
          <div className="iv-history">
            {history.map((h) => (
              <div key={h.id} className="iv-hist-row">
                <span className={`iv-hist-flag ${h.status}`}>
                  {h.status === 'answered' ? '✓' : '⏸'}
                </span>
                <span className="iv-hist-q">{h.question}</span>
                <span className="iv-hist-result">{h.result || '—'}</span>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
