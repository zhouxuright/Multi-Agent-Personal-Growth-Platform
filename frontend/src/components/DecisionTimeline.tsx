import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import type { Decision, DecisionQuality, DecisionStats } from '../types'
import { AGENT_META } from '../types'
import { fmtTime } from '../utils'
import { useToast } from './Toast'

const OUTCOME_LABEL: Record<string, string> = {
  pending: '待评',
  accepted: '采纳',
  rejected: '否决',
  ignored: '忽略',
}

const FILTERS = [
  { key: '', label: '全部' },
  { key: 'pending', label: '待评' },
  { key: 'accepted', label: '已采纳' },
  { key: 'rejected', label: '已否决' },
]

const VERDICTS = [
  { key: 'right', label: '当时判断对了' },
  { key: 'mixed', label: '只对了一部分' },
  { key: 'wrong', label: '判断错了' },
]

export default function DecisionTimeline() {
  const toast = useToast()
  const [items, setItems] = useState<Decision[]>([])
  const [stats, setStats] = useState<DecisionStats | null>(null)
  const [quality, setQuality] = useState<DecisionQuality | null>(null)
  const [due, setDue] = useState<Decision[]>([])
  const [outcome, setOutcome] = useState('')
  const [kind, setKind] = useState('')
  const [open, setOpen] = useState<number | null>(null)
  const [reviewing, setReviewing] = useState<number | null>(null)
  const [notes, setNotes] = useState<Record<number, string>>({})
  const [busy, setBusy] = useState<number | null>(null)

  const load = useCallback(() => {
    api
      .decisions({ kind, outcome, limit: 40 })
      .then(setItems)
      .catch(() => setItems([]))
  }, [kind, outcome])

  const loadStats = useCallback(() => {
    api.decisionStats(30).then(setStats).catch(() => setStats(null))
    api.decisionQuality(90).then(setQuality).catch(() => setQuality(null))
    api.decisionsDue(6).then(setDue).catch(() => setDue([]))
  }, [])

  useEffect(() => {
    load()
  }, [load])

  useEffect(() => {
    loadStats()
  }, [loadStats])

  async function mark(item: Decision, next: string) {
    setBusy(item.id)
    try {
      await api.markDecision(item.id, next)
      toast(next === 'accepted' ? '已记为采纳' : '已记为否决', 'ok')
      load()
      loadStats()
    } catch (e: any) {
      toast(e.message || '标记失败', 'err')
    } finally {
      setBusy(null)
    }
  }

  async function submitVerdict(item: Decision, verdict: string) {
    setBusy(item.id)
    try {
      await api.reviewDecision(item.id, verdict, (notes[item.id] || '').trim())
      toast(
        verdict === 'right'
          ? '记下了：判断对了'
          : verdict === 'wrong'
            ? '记下了：判断错了'
            : verdict === 'mixed'
              ? '记下了：部分对'
              : '已撤销回看',
        'ok',
      )
      setReviewing(null)
      setNotes((n) => ({ ...n, [item.id]: '' }))
      load()
      loadStats()
    } catch (e: any) {
      toast(e.message || '回看失败', 'err')
    } finally {
      setBusy(null)
    }
  }

  const overall = stats?.overall
  const judged = overall?.judged || 0
  const cal = (quality?.calibration || []).filter((c) => c.total > 0)

  return (
    <div className="card mt-16">
      <div className="card-head">
        <div>
          <div className="card-title">它是怎么想的</div>
          <div className="card-desc">
            每次自动判断都留了依据：今天先做哪个、目标怎么拆、会诊听谁的、什么时候插话。
            执行计划会自动算采纳，撤销自动算否决，你也可以在这里手动改判。
            采纳与否只说明你听没听它的；隔几天再回填一句「当时那个判断到底对不对」，
            才知道它该不该被更信任。
          </div>
        </div>
        <span className="tag tag-soft">
          {overall ? (judged ? `近 30 天采纳率 ${overall.rate}%` : `近 30 天 ${overall.total} 条待评`) : '暂无记录'}
        </span>
      </div>

      {stats && stats.by_kind.length > 0 && (
        <div className="dec-kinds mt-16">
          {stats.by_kind.map((k) => (
            <div key={k.kind} className="dec-kind">
              <div className="dec-kind-top">
                <span className="dec-kind-label">{k.label}</span>
                <span className="dec-kind-num tiny dim">
                  {k.judged ? `${k.rate}% · ${k.judged} 条已评` : `${k.total} 条待评`}
                </span>
              </div>
              <div className="dec-kind-bar">
                <span style={{ width: `${k.judged ? k.rate : 0}%` }} />
              </div>
            </div>
          ))}
        </div>
      )}

      {quality && (quality.reviewed > 0 || quality.due > 0) && (
        <div className="dec-quality mt-16">
          <div className="dec-q-head">
            <span className="dec-q-title">判断质量</span>
            <span className="tiny dim">近 90 天 · 采纳率看「听没听」，准确率看「对不对」</span>
          </div>

          {quality.reviewed === 0 ? (
            <div className="dec-q-empty tiny dim">
              还没有回看过任何一条，所以还谈不上准不准。下面列了 {quality.due} 条已经到期的判断，
              挑几条点一下「对 / 部分对 / 错」，这里才会长出数字。
            </div>
          ) : (
            <>
              <div className="dec-q-grid">
                <div className="dec-q-stat">
                  <div className="dec-q-num">{quality.accuracy}%</div>
                  <div className="tiny dim">准确率 · {quality.reviewed} 条已回看，部分对算半条</div>
                </div>
                <div className="dec-q-stat">
                  <div className="dec-q-trio">
                    <span className="dec-q-trio-item dec-q-right">
                      <b>{quality.right}</b> 对
                    </span>
                    <span className="dec-q-trio-item dec-q-mixed">
                      <b>{quality.mixed}</b> 部分对
                    </span>
                    <span className="dec-q-trio-item dec-q-wrong">
                      <b>{quality.wrong}</b> 错
                    </span>
                  </div>
                  <div className="tiny dim">回看结论分布</div>
                </div>
                <div className="dec-q-stat">
                  <div className="dec-q-num">{quality.coverage}%</div>
                  <div className="tiny dim">回看覆盖率 · 还有 {quality.due} 条到期没回填</div>
                </div>
              </div>

              {cal.length > 0 && (
                <div className="dec-cal">
                  <div className="tiny dim">置信度校准：说有多大把握，实际对了几成</div>
                  <div className="dec-cal-rows">
                    {cal.map((c) => (
                      <div key={c.label} className="dec-cal-row">
                        <span className="dec-cal-label">{c.label}</span>
                        <div className="dec-cal-bar">
                          <span style={{ width: `${c.accuracy}%` }} />
                          <i style={{ left: `${Number(c.label.split('-')[0])}%` }} />
                        </div>
                        <span className="dec-cal-num tiny dim">
                          {c.accuracy}% · {c.total} 条
                        </span>
                      </div>
                    ))}
                  </div>
                  <div className="dec-cal-tip tiny dim">
                    竖线是这一档自己声称的把握。柱子明显低于竖线，说明它比自己以为的要不可靠。
                  </div>
                </div>
              )}
            </>
          )}
        </div>
      )}

      {due.length > 0 && (
        <div className="dec-due mt-16">
          <div className="dec-due-head">
            <span className="dec-due-title">该回看了</span>
            <span className="tiny dim">
              这些判断已经隔了一段时间，现在应该能看出对不对了。回填之后准确率才有意义。
            </span>
          </div>
          {due.map((d) => (
            <div key={d.id} className="dec-due-item">
              <span className="dec-kind-tag">{d.kind_label}</span>
              <span className="dec-due-text">{d.title}</span>
              <span className="tiny dim">{d.review_at ? fmtTime(d.review_at) : ''} 到期</span>
              <div className="dec-due-acts">
                {VERDICTS.map((v) => (
                  <button
                    key={v.key}
                    className={`btn btn-ghost btn-xs dec-v-${v.key}`}
                    onClick={() => submitVerdict(d, v.key)}
                    disabled={busy === d.id}
                  >
                    {v.label}
                  </button>
                ))}
              </div>
            </div>
          ))}
        </div>
      )}

      <div className="dec-filters mt-16">
        {FILTERS.map((f) => (
          <button
            key={f.key}
            className={`chip ${outcome === f.key ? 'on' : ''}`}
            onClick={() => setOutcome(f.key)}
          >
            {f.label}
          </button>
        ))}
        {stats && stats.by_kind.length > 0 && (
          <select className="dec-kind-select" value={kind} onChange={(e) => setKind(e.target.value)}>
            <option value="">全部类型</option>
            {stats.by_kind.map((k) => (
              <option key={k.kind} value={k.kind}>
                {k.label}
              </option>
            ))}
          </select>
        )}
      </div>

      {items.length === 0 && (
        <div className="mem-empty mt-12">
          这个筛选下还没有记录。每天早上 8 点的作战地图、目标拆解、团队会诊、条件触发都会往这里写一条，
          跑一次就有的看。
        </div>
      )}

      <div className="dec-list mt-12">
        {items.map((item) => {
          const am = AGENT_META[item.agent_code]
          const isOpen = open === item.id
          const isReviewing = reviewing === item.id
          return (
            <div key={item.id} className={`dec-item dec-${item.outcome}`}>
              <div className="dec-line">
                <span className="dec-dot" style={{ background: am?.color || '#8b90a6' }} />
                <div className="dec-body">
                  <div className="dec-title">
                    <span className="dec-kind-tag">{item.kind_label}</span>
                    {item.title}
                  </div>
                  <div className="dec-meta tiny dim">
                    <span>{fmtTime(item.created_at)}</span>
                    <span>·</span>
                    <span>{item.agent_name}</span>
                    <span>·</span>
                    <span>{item.engine === 'llm' ? '模型判断' : item.engine === 'plan' ? '计划执行' : '规则判断'}</span>
                    <span>·</span>
                    <span>置信 {Math.round(item.confidence * 100)}%</span>
                    {item.review_due && (
                      <>
                        <span>·</span>
                        <span className="dec-due-flag">该回看了</span>
                      </>
                    )}
                  </div>
                </div>
                <div className="dec-badges">
                  {item.verdict && (
                    <span className={`dec-verdict dec-vd-${item.verdict}`} title={item.verdict_note || ''}>
                      {item.verdict_label}
                    </span>
                  )}
                  <span className={`dec-outcome dec-out-${item.outcome}`}>
                    {OUTCOME_LABEL[item.outcome] || item.outcome}
                  </span>
                </div>
              </div>

              {isOpen && (
                <div className="dec-detail">
                  <div className="dec-detail-label tiny dim">当时的依据</div>
                  <ul className="dec-rationale">
                    {item.rationale.length ? (
                      item.rationale.map((r, i) => <li key={i}>{r}</li>)
                    ) : (
                      <li className="dim">没有记录依据</li>
                    )}
                  </ul>
                  {item.outcome_note && (
                    <div className="dec-note tiny dim">采纳备注：{item.outcome_note}</div>
                  )}
                  {item.verdict && (
                    <div className="dec-note tiny dim">
                      回看结论：{item.verdict_label}
                      {item.reviewed_at ? ` · ${fmtTime(item.reviewed_at)}` : ''}
                      {item.verdict_note ? ` · ${item.verdict_note}` : ''}
                    </div>
                  )}
                </div>
              )}

              {isReviewing && (
                <div className="dec-review">
                  <div className="tiny dim">
                    回看是隔一段时间才做的事——刚做完时看不出对错，只能看出自己喜不喜欢。
                    现在回头看，这个判断：
                  </div>
                  <input
                    className="dec-review-note"
                    placeholder="补一句为什么（可选），比如「顺序对，但漏了紧急的那条」"
                    value={notes[item.id] || ''}
                    maxLength={255}
                    onChange={(e) => setNotes((n) => ({ ...n, [item.id]: e.target.value }))}
                  />
                  <div className="dec-review-acts">
                    {VERDICTS.map((v) => (
                      <button
                        key={v.key}
                        className={`btn btn-ghost btn-xs dec-v-${v.key}`}
                        onClick={() => submitVerdict(item, v.key)}
                        disabled={busy === item.id}
                      >
                        {v.label}
                      </button>
                    ))}
                    {item.verdict && (
                      <button
                        className="btn btn-ghost btn-xs"
                        onClick={() => submitVerdict(item, '')}
                        disabled={busy === item.id}
                        title="标错了，退回未回看状态"
                      >
                        撤销回看
                      </button>
                    )}
                    <button className="btn btn-ghost btn-xs" onClick={() => setReviewing(null)}>
                      取消
                    </button>
                  </div>
                </div>
              )}

              <div className="dec-actions">
                <button className="btn btn-ghost btn-xs" onClick={() => setOpen(isOpen ? null : item.id)}>
                  {isOpen ? '收起依据' : '看依据'}
                </button>
                <button
                  className="btn btn-ghost btn-xs"
                  onClick={() => setReviewing(isReviewing ? null : item.id)}
                >
                  {item.verdict ? '改判' : '回看'}
                </button>
                {item.outcome !== 'accepted' && (
                  <button
                    className="btn btn-ghost btn-xs"
                    onClick={() => mark(item, 'accepted')}
                    disabled={busy === item.id}
                  >
                    采纳
                  </button>
                )}
                {item.outcome !== 'rejected' && (
                  <button
                    className="btn btn-ghost btn-xs dec-reject"
                    onClick={() => mark(item, 'rejected')}
                    disabled={busy === item.id}
                  >
                    否决
                  </button>
                )}
              </div>
            </div>
          )
        })}
      </div>
    </div>
  )
}
