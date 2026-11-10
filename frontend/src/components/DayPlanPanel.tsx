import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import type { DayPlan, UnscheduledTask } from '../types'
import { useToast } from './Toast'

const KINDS: Record<string, { label: string; color: string }> = {
  work: { label: '专注', color: '#7c5cff' },
  break: { label: '休息', color: '#34d399' },
  personal: { label: '个人', color: '#fbbf24' },
  routine: { label: '例行', color: '#38bdf8' },
}

const SLOTS = [15, 30, 45, 60, 90]

function today(): string {
  const d = new Date()
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

function hhmm(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(d.getHours())}:${pad(d.getMinutes())}`
}

export default function DayPlanPanel({ onActivity }: { onActivity?: () => void }) {
  const toast = useToast()
  const [plan, setPlan] = useState<DayPlan | null>(null)
  const [date, setDate] = useState(today())
  const [slot, setSlot] = useState(30)
  const [horizon, setHorizon] = useState(3)
  const [busy, setBusy] = useState(false)
  const [open, setOpen] = useState(false)
  const [unscheduled, setUnscheduled] = useState<UnscheduledTask[]>([])
  const [form, setForm] = useState({ title: '', start: '14:00', minutes: 30, kind: 'work' })

  const load = useCallback(() => {
    api
      .dayPlan(date)
      .then(setPlan)
      .catch(() => setPlan(null))
  }, [date])

  useEffect(() => {
    load()
  }, [load])

  async function runAuto() {
    setBusy(true)
    try {
      const res = await api.autoPlan({ date, slot_min: slot, horizon })
      setUnscheduled(res.unscheduled)
      toast(
        res.created
          ? `排了 ${res.created} 条${res.unscheduled.length ? `，${res.unscheduled.length} 条排不下` : ''}`
          : '没有可排的任务，或今天没有空档了',
        res.created ? 'ok' : 'err',
      )
      load()
      onActivity?.()
    } catch (e: any) {
      toast(e.message || '排程失败', 'err')
    } finally {
      setBusy(false)
    }
  }

  async function clearAuto() {
    setBusy(true)
    try {
      const res = await api.clearAuto(date)
      toast(res.deleted ? `清掉 ${res.deleted} 个自动块` : '当天没有自动排程', res.deleted ? 'ok' : 'err')
      setUnscheduled([])
      load()
    } catch (e: any) {
      toast(e.message || '清理失败', 'err')
    } finally {
      setBusy(false)
    }
  }

  async function addBlock() {
    const title = form.title.trim()
    if (!title) {
      toast('先写个标题', 'err')
      return
    }
    const [h, m] = form.start.split(':').map(Number)
    const start = new Date(`${date}T00:00:00`)
    start.setHours(h || 0, m || 0, 0, 0)
    const end = new Date(start.getTime() + Math.max(10, form.minutes) * 60000)
    try {
      await api.createBlock({
        title,
        start_at: `${date}T${form.start}:00`,
        end_at: `${date}T${hhmm(end)}:00`,
        kind: form.kind,
      })
      toast('已排入', 'ok')
      setForm({ ...form, title: '' })
      setOpen(false)
      load()
      onActivity?.()
    } catch (e: any) {
      toast(e.message || '排入失败', 'err')
    }
  }

  async function finish(id: number) {
    try {
      await api.finishBlock(id)
      toast('已完成', 'ok')
      load()
      onActivity?.()
    } catch (e: any) {
      toast(e.message || '操作失败', 'err')
    }
  }

  async function remove(id: number) {
    try {
      await api.deleteBlock(id)
      load()
    } catch (e: any) {
      toast(e.message || '删除失败', 'err')
    }
  }

  const loadPct = plan?.load ?? 0
  const tight = loadPct >= 85

  return (
    <div className="card mt-16">
      <div className="card-head">
        <div>
          <div className="card-title">今天几点做什么</div>
          <div className="card-desc">
            清单只说「有哪些事」，日程才回答「几点做」。排进时间轴之后，
            10 条待办会立刻现原形——空档就那么多。自动排程按优先级往空档里填，
            填不下的会老实告诉你，不会假装今天塞得下。
          </div>
        </div>
        <span className={`tag tag-soft ${tight ? 'dp-tight' : ''}`}>
          {plan ? `${plan.total} 个块 · 占用 ${loadPct}%` : '还没有日程'}
        </span>
      </div>

      <div className="dp-toolbar mt-16">
        <input
          type="date"
          className="dp-date"
          value={date}
          onChange={(e) => setDate(e.target.value || today())}
        />
        <label className="dp-field">
          <span className="tiny dim">每块</span>
          <select value={slot} onChange={(e) => setSlot(Number(e.target.value))}>
            {SLOTS.map((s) => (
              <option key={s} value={s}>
                {s} 分钟
              </option>
            ))}
          </select>
        </label>
        <label className="dp-field">
          <span className="tiny dim">提前看几天</span>
          <select value={horizon} onChange={(e) => setHorizon(Number(e.target.value))}>
            {[0, 1, 3, 5, 7].map((d) => (
              <option key={d} value={d}>
                {d === 0 ? '只排今天到期' : `${d} 天`}
              </option>
            ))}
          </select>
        </label>
        <button className="btn btn-primary btn-sm" onClick={runAuto} disabled={busy}>
          {busy ? '排程中…' : '自动排程'}
        </button>
        <button className="btn btn-ghost btn-sm" onClick={clearAuto} disabled={busy}>
          清掉自动排的
        </button>
        <button className="btn btn-ghost btn-sm" onClick={() => setOpen((v) => !v)}>
          {open ? '收起' : '＋ 手动排一块'}
        </button>
      </div>

      {open && (
        <div className="dp-form mt-12">
          <label className="dp-field dp-grow">
            <span className="tiny dim">做什么</span>
            <input
              value={form.title}
              placeholder="例如：写周报 / 午休 / 通勤"
              onChange={(e) => setForm({ ...form, title: e.target.value })}
            />
          </label>
          <label className="dp-field">
            <span className="tiny dim">开始</span>
            <input
              type="time"
              value={form.start}
              onChange={(e) => setForm({ ...form, start: e.target.value })}
            />
          </label>
          <label className="dp-field dp-narrow">
            <span className="tiny dim">多久（分钟）</span>
            <input
              type="number"
              min={10}
              max={480}
              value={form.minutes}
              onChange={(e) => setForm({ ...form, minutes: Number(e.target.value) })}
            />
          </label>
          <label className="dp-field">
            <span className="tiny dim">类型</span>
            <select value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value })}>
              {Object.entries(KINDS).map(([k, v]) => (
                <option key={k} value={k}>
                  {v.label}
                </option>
              ))}
            </select>
          </label>
          <button className="btn btn-primary btn-sm" onClick={addBlock}>
            排入
          </button>
        </div>
      )}

      {plan && plan.conflicts.length > 0 && (
        <div className="dp-conflict mt-12">
          <div className="dp-conflict-title">
            {plan.conflicts.length} 处时间冲突——同一个时段排了两件事
          </div>
          {plan.conflicts.map((c) => (
            <div key={`${c.a_id}-${c.b_id}`} className="dp-conflict-row tiny">
              {c.at.replace('T', ' ')} · 「{c.a_title}」和「{c.b_title}」重叠 {c.minutes} 分钟
            </div>
          ))}
        </div>
      )}

      {plan && plan.total > 0 && (
        <div className="dp-load mt-12">
          <div className="dp-load-bar">
            <span style={{ width: `${Math.min(100, loadPct)}%` }} className={tight ? 'tight' : ''} />
          </div>
          <div className="dp-load-meta tiny dim">
            <span>已排 {plan.planned_min} 分钟（其中专注 {plan.work_min} 分钟）</span>
            <span>空档 {plan.free_min} 分钟</span>
            <span>完成 {plan.done}/{plan.total}</span>
          </div>
        </div>
      )}

      {plan && plan.total === 0 && (
        <div className="mem-empty mt-12">
          这天还没有任何时间块。点「自动排程」让它按优先级填一遍，或者手动排一块试试。
        </div>
      )}

      <div className="dp-list mt-12">
        {(plan?.blocks || []).map((b) => {
          const meta = KINDS[b.kind] || KINDS.work
          return (
            <div key={b.id} className={`dp-block ${b.status === 'done' ? 'done' : ''}`}>
              <div className="dp-time">{b.time_label}</div>
              <div className="dp-bar" style={{ background: meta.color }} />
              <div className="dp-main">
                <div className="dp-title">
                  {b.title}
                  {b.source === 'auto' && <span className="tag tag-soft dp-badge">自动</span>}
                  {b.status === 'done' && <span className="tag tag-soft dp-badge">已完成</span>}
                </div>
                <div className="dp-sub tiny dim">
                  {meta.label} · {b.minutes} 分钟{b.note ? ` · ${b.note}` : ''}
                </div>
              </div>
              <div className="dp-acts">
                {b.status !== 'done' && (
                  <button className="btn btn-ghost btn-xs" onClick={() => finish(b.id)}>
                    做完
                  </button>
                )}
                <button className="btn btn-ghost btn-xs dp-del" onClick={() => remove(b.id)}>
                  删
                </button>
              </div>
            </div>
          )
        })}
      </div>

      {unscheduled.length > 0 && (
        <div className="dp-unscheduled mt-12">
          <div className="tiny dim">这次没排进去的（不是丢了，是今天真放不下）</div>
          {unscheduled.map((u) => (
            <div key={u.task_id} className="dp-unsched-row tiny">
              <span className="dp-unsched-title">{u.title}</span>
              <span className="dim">{u.reason}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
