import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import type { Habit, Notification } from '../types'
import { DOMAINS } from '../types'
import { Modal } from '../components/ui'
import Markdown from '../components/Markdown'
import { useToast } from '../components/Toast'

const WEEK_LABELS = Array.from({ length: 7 }, (_, i) => {
  const d = new Date()
  d.setDate(d.getDate() - (6 - i))
  return '日一二三四五六'[d.getDay()]
})

export default function Habits({ refresh }: { refresh: () => void }) {
  const toast = useToast()
  const [habits, setHabits] = useState<Habit[]>([])
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState<number | null>(null)
  const [open, setOpen] = useState(false)
  const [form, setForm] = useState({ name: '', domain: 'health', icon: '✅', target_per_week: 7 })
  const [advice, setAdvice] = useState<Notification | null>(null)
  const [asking, setAsking] = useState(false)
  const [showAdvice, setShowAdvice] = useState(false)

  const load = useCallback(async () => {
    try {
      setHabits(await api.habits())
    } catch (e: any) {
      toast(e.message || '加载失败', 'err')
    } finally {
      setLoading(false)
    }
  }, [toast])

  useEffect(() => {
    load()
  }, [load])

  useEffect(() => {
    api
      .notifications(8)
      .then((list) => {
        const n = list.find((x) => x.type === 'habit_alert')
        if (n) setAdvice(n)
      })
      .catch(() => {
        /* 通知未就绪不影响打卡 */
      })
  }, [])

  async function askGuardian() {
    setAsking(true)
    try {
      const n = await api.triggerNotification('habit_alert', true)
      if (n) {
        setAdvice(n)
        setShowAdvice(true)
        toast('守夜已给出干预建议', 'ok')
      } else {
        toast('今天没有缺口，保持住', 'info')
      }
    } catch (e: any) {
      toast(e.message || '守夜暂时无法响应', 'err')
    } finally {
      setAsking(false)
    }
  }

  async function checkin(h: Habit) {
    if (h.checked_today) return
    setBusy(h.id)
    try {
      const res = await api.checkin(h.id)
      toast(`${h.name} 打卡成功 · +${res.xp_gained} XP · 连续 ${res.streak} 天`, 'ok')
      await load()
      refresh()
    } catch (e: any) {
      toast(e.message || '打卡失败', 'err')
    } finally {
      setBusy(null)
    }
  }

  async function remove(h: Habit) {
    try {
      await api.deleteHabit(h.id)
      setHabits((prev) => prev.filter((x) => x.id !== h.id))
      refresh()
    } catch (e: any) {
      toast(e.message || '删除失败', 'err')
    }
  }

  async function submit() {
    if (!form.name.trim()) {
      toast('请填写习惯名称', 'err')
      return
    }
    try {
      await api.createHabit({ ...form, target_per_week: Number(form.target_per_week) } as Partial<Habit>)
      toast('习惯已创建', 'ok')
      setOpen(false)
      setForm({ name: '', domain: 'health', icon: '✅', target_per_week: 7 })
      await load()
      refresh()
    } catch (e: any) {
      toast(e.message || '创建失败', 'err')
    }
  }

  const doneToday = habits.filter((h) => h.checked_today).length
  const bestStreak = habits.reduce((m, h) => Math.max(m, h.streak), 0)

  return (
    <>
      <div className="flex justify-between items-center mb-16">
        <div className="flex gap-10">
          <span className="pill">
            今日 {doneToday}/{habits.length}
          </span>
          <span className="pill">最长连续 {bestStreak} 天</span>
          <span className="pill">打卡 +10 XP / 次</span>
        </div>
        <button className="btn btn-primary" onClick={() => setOpen(true)}>
          ＋ 新习惯
        </button>
      </div>

      {advice && (
        <div className="guardian-card">
          <div className="guardian-head">
            <span className="guardian-ava">🌙</span>
            <div style={{ flex: 1, minWidth: 0 }}>
              <div className="guardian-title">守夜 · 主动干预</div>
              <div className="tiny dim">
                {advice.title} · {advice.read ? '已读' : '未读'}
              </div>
            </div>
            <button className="btn btn-ghost btn-xs" onClick={() => setShowAdvice((v) => !v)}>
              {showAdvice ? '收起' : '展开'}
            </button>
            <button className="btn btn-xs" disabled={asking} onClick={askGuardian}>
              {asking ? '思考中…' : '让守夜重新评估'}
            </button>
          </div>
          {showAdvice && (
            <div className="guardian-body">
              <Markdown text={advice.content} />
            </div>
          )}
        </div>
      )}

      <div className="grid grid-3">
        {loading && [1, 2, 3].map((i) => <div key={i} className="skeleton" style={{ height: 178 }} />)}
        {!loading && habits.length === 0 && (
          <div className="card empty" style={{ gridColumn: '1 / -1' }}>
            <span className="empty-ico">◐</span>
            还没有习惯，从一个「小到不可能失败」的动作开始
          </div>
        )}
        {habits.map((h) => {
          const meta = DOMAINS[h.domain] || DOMAINS.health
          const rate = Math.round((h.week_days.filter(Boolean).length / h.target_per_week) * 100)
          return (
            <div key={h.id} className={`habit-card ${h.checked_today ? 'done' : ''}`}>
              <div className="flex items-start justify-between">
                <div className="flex items-center gap-10">
                  <div
                    style={{
                      width: 38,
                      height: 38,
                      borderRadius: 11,
                      display: 'grid',
                      placeItems: 'center',
                      fontSize: 19,
                      background: `${meta.color}18`,
                      border: `1px solid ${meta.color}30`,
                    }}
                  >
                    {h.icon}
                  </div>
                  <div>
                    <div style={{ fontSize: 13.5, fontWeight: 650 }}>{h.name}</div>
                    <div className="tiny dim">
                      {meta.label} · 每周 {h.target_per_week} 次
                    </div>
                  </div>
                </div>
                <button className="btn btn-ghost btn-xs" onClick={() => remove(h)} title="删除">
                  ✕
                </button>
              </div>

              <div className="flex items-center justify-between">
                <span className="streak-flame">🔥 {h.streak} 天</span>
                <span className="tiny dim">最佳 {h.best_streak} 天 · 累计 {h.total_checkins} 次</span>
              </div>

              <div className="week-dots">
                {h.week_days.map((on, i) => (
                  <div key={i} className={`week-dot ${on ? 'on' : ''}`}>
                    {WEEK_LABELS[i]}
                  </div>
                ))}
              </div>

              <div className="flex items-center justify-between gap-10">
                <div style={{ flex: 1 }}>
                  <div className="bar sm">
                    <i
                      style={{
                        width: `${Math.min(rate, 100)}%`,
                        background: `linear-gradient(90deg, ${meta.color}, ${meta.color}77)`,
                      }}
                    />
                  </div>
                  <div className="tiny dim mt-4">本周达成 {Math.min(rate, 100)}%</div>
                </div>
                <button
                  className={`btn btn-sm ${h.checked_today ? 'btn-done' : 'btn-primary'}`}
                  disabled={h.checked_today || busy === h.id}
                  onClick={() => checkin(h)}
                >
                  {busy === h.id ? <span className="spin" /> : h.checked_today ? '✓ 已打卡' : '打卡'}
                </button>
              </div>
            </div>
          )
        })}
      </div>

      <div className="card mt-16">
        <div className="card-head">
          <div>
            <div className="card-title">习惯不是靠意志力，是靠设计</div>
            <div className="card-desc">守夜（健康管家）会在你断签之前介入</div>
          </div>
        </div>
        <div className="grid grid-3" style={{ gap: 12 }}>
          {[
            ['① 降低启动摩擦', '把动作缩小到 2 分钟能完成，先建立「不中断」的记录。'],
            ['② 绑定已有锚点', '接在固定动作之后（起床→喝水），让环境替你提醒。'],
            ['③ 只追连续天数', '断一天不可怕，连续中断两天才是系统崩坏的信号。'],
          ].map(([t, d]) => (
            <div
              key={t}
              style={{
                padding: 14,
                borderRadius: 12,
                background: 'rgba(255,255,255,0.028)',
                border: '1px solid rgba(255,255,255,0.06)',
              }}
            >
              <div className="bold small mb-8">{t}</div>
              <div className="tiny muted" style={{ lineHeight: 1.7 }}>
                {d}
              </div>
            </div>
          ))}
        </div>
      </div>

      <Modal open={open} onClose={() => setOpen(false)} title="新建习惯">
        <div className="grid gap-12">
          <div>
            <div className="tiny muted mb-8">习惯名称</div>
            <input
              placeholder="例如：早起 6:30"
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
            />
          </div>
          <div className="grid grid-2" style={{ gap: 12 }}>
            <div>
              <div className="tiny muted mb-8">领域</div>
              <select
                value={form.domain}
                onChange={(e) => setForm({ ...form, domain: e.target.value })}
              >
                {Object.entries(DOMAINS).map(([k, v]) => (
                  <option key={k} value={k}>
                    {v.label}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <div className="tiny muted mb-8">图标</div>
              <input
                value={form.icon}
                maxLength={2}
                onChange={(e) => setForm({ ...form, icon: e.target.value })}
              />
            </div>
          </div>
          <div>
            <div className="tiny muted mb-8">每周目标次数</div>
            <input
              type="number"
              min={1}
              max={7}
              value={form.target_per_week}
              onChange={(e) => setForm({ ...form, target_per_week: Number(e.target.value) })}
            />
          </div>
          <button className="btn btn-primary" onClick={submit}>
            创建习惯
          </button>
        </div>
      </Modal>
    </>
  )
}
