import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import type { Goal, ParsedTask, Task } from '../types'
import { DOMAINS, PRIORITY_LABEL } from '../types'
import { Modal } from '../components/ui'
import BulkImport from '../components/BulkImport'
import DayPlanPanel from '../components/DayPlanPanel'
import PlanCard from '../components/PlanCard'
import { useToast } from '../components/Toast'
import { fmtDay } from '../utils'

export default function GoalsTasks({ refresh }: { refresh: () => void }) {
  const toast = useToast()
  const [goals, setGoals] = useState<Goal[]>([])
  const [tasks, setTasks] = useState<Task[]>([])
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState<number | null>(null)
  const [goalOpen, setGoalOpen] = useState(false)
  const [taskOpen, setTaskOpen] = useState(false)
  const [bulkOpen, setBulkOpen] = useState(false)
  const [quickText, setQuickText] = useState('')
  const [parsing, setParsing] = useState(false)
  const [parsed, setParsed] = useState<ParsedTask | null>(null)

  // 目标反推（F）：一句话 → 计划卡
  const [decomposeText, setDecomposeText] = useState('')
  const [decomposeDate, setDecomposeDate] = useState('')
  const [decomposing, setDecomposing] = useState(false)
  const [planId, setPlanId] = useState(0)

  const [goalForm, setGoalForm] = useState({
    title: '',
    domain: 'knowledge',
    description: '',
    target_date: '',
  })
  const [taskForm, setTaskForm] = useState({
    title: '',
    domain: 'efficiency',
    priority: 2,
    goal_id: '',
    due_date: '',
    xp_reward: 20,
  })

  const load = useCallback(async () => {
    try {
      const [g, t] = await Promise.all([api.goals(), api.tasks()])
      setGoals(g)
      setTasks(t)
    } catch (e: any) {
      toast(e.message || '加载失败', 'err')
    } finally {
      setLoading(false)
    }
  }, [toast])

  useEffect(() => {
    load()
  }, [load])

  async function complete(t: Task) {
    setBusy(t.id)
    try {
      const res = await api.completeTask(t.id)
      toast(`「${t.title}」完成 · +${res.xp_gained} XP`, 'ok')
      if (res.level_up) toast(`升级到 Lv.${res.new_level}！`, 'ok')
      await load()
      refresh()
    } catch (e: any) {
      toast(e.message || '操作失败', 'err')
    } finally {
      setBusy(null)
    }
  }

  async function removeTask(t: Task) {
    try {
      await api.deleteTask(t.id)
      setTasks((prev) => prev.filter((x) => x.id !== t.id))
      refresh()
    } catch (e: any) {
      toast(e.message || '删除失败', 'err')
    }
  }

  async function submitGoal() {
    if (!goalForm.title.trim()) {
      toast('请填写目标名称', 'err')
      return
    }
    try {
      await api.createGoal({
        title: goalForm.title,
        domain: goalForm.domain,
        description: goalForm.description,
        target_date: goalForm.target_date || null,
      } as Partial<Goal>)
      toast('目标已创建', 'ok')
      setGoalOpen(false)
      setGoalForm({ title: '', domain: 'knowledge', description: '', target_date: '' })
      await load()
      refresh()
    } catch (e: any) {
      toast(e.message || '创建失败', 'err')
    }
  }

  async function submitTask() {
    if (!taskForm.title.trim()) {
      toast('请填写任务名称', 'err')
      return
    }
    try {
      await api.createTask({
        title: taskForm.title,
        domain: taskForm.domain,
        priority: Number(taskForm.priority),
        goal_id: taskForm.goal_id ? Number(taskForm.goal_id) : null,
        due_date: taskForm.due_date || null,
        xp_reward: Number(taskForm.xp_reward),
      } as Partial<Task>)
      toast('任务已创建', 'ok')
      setTaskOpen(false)
      setTaskForm({ title: '', domain: 'efficiency', priority: 2, goal_id: '', due_date: '', xp_reward: 20 })
      await load()
      refresh()
    } catch (e: any) {
      toast(e.message || '创建失败', 'err')
    }
  }

  async function doParse() {
    const text = quickText.trim()
    if (!text) {
      toast('先用一句话描述任务', 'err')
      return
    }
    setParsing(true)
    try {
      const res = await api.parseTask(text)
      setParsed(res)
    } catch (e: any) {
      toast(e.message || '解析失败', 'err')
    } finally {
      setParsing(false)
    }
  }

  async function runDecompose() {
    const title = decomposeText.trim()
    if (title.length < 2) {
      toast('把目标说完整一点，比如「三个月内跑完半马」', 'err')
      return
    }
    setDecomposing(true)
    try {
      const plan = await api.decomposeGoal({
        title,
        target_date: decomposeDate || undefined,
      })
      setPlanId(plan.id)
      toast(`拆成 ${plan.steps.length} 步，确认后一次性创建`, 'ok')
    } catch (e: any) {
      toast(e.message || '拆解失败', 'err')
    } finally {
      setDecomposing(false)
    }
  }

  async function confirmQuick() {
    if (!parsed) return
    try {
      await api.createTask({
        title: parsed.title,
        domain: parsed.domain,
        priority: parsed.priority,
        due_date: parsed.due_date,
        xp_reward: parsed.xp_reward,
      } as Partial<Task>)
      toast(`已创建：${parsed.title}`, 'ok')
      setParsed(null)
      setQuickText('')
      await load()
      refresh()
    } catch (e: any) {
      toast(e.message || '创建失败', 'err')
    }
  }

  const todo = tasks.filter((t) => t.status !== 'done')
  const done = tasks.filter((t) => t.status === 'done')

  return (
    <>
      <div className="quick-bar">
        <span style={{ fontSize: 15, flexShrink: 0 }}>✨</span>
        <input
          placeholder="一句话建任务：明天下午三点前写完接口联调，P1"
          value={quickText}
          onChange={(e) => setQuickText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') doParse()
          }}
        />
        <button className="btn btn-primary btn-sm" onClick={doParse} disabled={parsing}>
          {parsing ? <span className="spin" /> : '解析'}
        </button>
      </div>

      {parsed && (
        <div className="quick-preview">
          <span
            className="tag"
            style={{
              background: `${(DOMAINS[parsed.domain] || DOMAINS.efficiency).color}1f`,
              color: (DOMAINS[parsed.domain] || DOMAINS.efficiency).color,
            }}
          >
            {(DOMAINS[parsed.domain] || DOMAINS.efficiency).label}
          </span>
          <span className="bold small">{parsed.title}</span>
          <span className={`tag prio-${parsed.priority}`}>{PRIORITY_LABEL[parsed.priority]}</span>
          <span className="tag tag-soft">{fmtDay(parsed.due_date)}</span>
          <span className="tag tag-soft">+{parsed.xp_reward} XP</span>
          <span className="tiny dim">
            {parsed.source === 'llm' ? 'LLM 解析' : '规则解析'} ·{' '}
            {Math.round(parsed.confidence * 100)}%
          </span>
          <div className="flex gap-8" style={{ marginLeft: 'auto' }}>
            <button className="btn btn-ghost btn-xs" onClick={() => setParsed(null)}>
              取消
            </button>
            <button className="btn btn-primary btn-xs" onClick={confirmQuick}>
              确认创建
            </button>
          </div>
        </div>
      )}

      <div className="decompose-bar">
        <div className="decompose-head">
          <span className="decompose-ico">◈</span>
          <div>
            <div className="decompose-title">目标反推</div>
            <div className="decompose-desc">
              说一句目标，Agent 拆成目标 + 任务 + 习惯，确认后才落库，不满意可整份撤销
            </div>
          </div>
        </div>
        <div className="decompose-form">
          <input
            placeholder="例如：三个月内跑完半程马拉松"
            value={decomposeText}
            maxLength={80}
            onChange={(e) => setDecomposeText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') runDecompose()
            }}
          />
          <input
            className="decompose-date"
            type="date"
            value={decomposeDate}
            onChange={(e) => setDecomposeDate(e.target.value)}
            title="目标日期（可留空）"
          />
          <button className="btn btn-primary btn-sm" onClick={runDecompose} disabled={decomposing}>
            {decomposing ? <span className="spin" /> : '拆解'}
          </button>
        </div>
        {planId > 0 && (
          <div className="decompose-plan">
            <PlanCard
              planId={planId}
              onDone={() => {
                // 不清 planId：执行完要能接着看到结果并撤销，卡片消失就没法退了
                load()
                refresh()
              }}
            />
          </div>
        )}
      </div>

      <div className="flex justify-between items-center mb-16">
        <div className="flex gap-10">
          <span className="pill">进行中目标 {goals.filter((g) => g.status === 'active').length}</span>
          <span className="pill">待办 {todo.length}</span>
          <span className="pill">已完成 {done.length}</span>
        </div>
        <div className="flex gap-8">
          <button className="btn" onClick={() => setGoalOpen(true)}>
            ＋ 新目标
          </button>
          <button className="btn" onClick={() => setBulkOpen(true)}>
            批量粘贴
          </button>
          <button className="btn btn-primary" onClick={() => setTaskOpen(true)}>
            ＋ 新任务
          </button>
        </div>
      </div>

      <div className="section-title" style={{ marginTop: 0 }}>
        目标
      </div>
      <div className="grid grid-2">
        {loading && [1, 2].map((i) => <div key={i} className="skeleton" style={{ height: 132 }} />)}
        {!loading && goals.length === 0 && (
          <div className="card empty">
            <span className="empty-ico">◎</span>
            还没有目标，先立一个 30 天可验证的目标
          </div>
        )}
        {goals.map((g) => {
          const meta = DOMAINS[g.domain] || DOMAINS.efficiency
          return (
            <div key={g.id} className="card">
              <div className="flex items-start justify-between gap-12">
                <div style={{ minWidth: 0 }}>
                  <div className="flex items-center gap-8 mb-8">
                    <span className="tag" style={{ background: `${meta.color}1f`, color: meta.color }}>
                      {meta.label}
                    </span>
                    <span className="tag tag-soft">
                      {g.task_done}/{g.task_total} 任务
                    </span>
                    {g.status === 'done' && <span className="tag tag-soft">已完成</span>}
                  </div>
                  <div style={{ fontSize: 14.5, fontWeight: 650, letterSpacing: -0.2 }}>
                    {g.title}
                  </div>
                  <div className="tiny muted mt-4" style={{ lineHeight: 1.6 }}>
                    {g.description || '暂无描述'}
                  </div>
                </div>
                <div
                  style={{
                    fontSize: 24,
                    fontWeight: 720,
                    color: meta.color,
                    letterSpacing: -1,
                    flexShrink: 0,
                  }}
                >
                  {g.progress}
                  <span style={{ fontSize: 12, color: '#5c6178' }}>%</span>
                </div>
              </div>
              <div className="bar mt-12">
                <i style={{ width: `${g.progress}%`, background: `linear-gradient(90deg, ${meta.color}, ${meta.color}88)` }} />
              </div>
              <div className="flex justify-between tiny dim mt-8">
                <span>{g.target_date ? fmtDay(g.target_date) : '无截止日期'}</span>
                <span>进度由任务完成度自动同步</span>
              </div>
            </div>
          )
        })}
      </div>

      <div className="section-title">待办任务</div>
      <div className="card" style={{ padding: 10 }}>
        {todo.length === 0 && (
          <div className="empty">
            <span className="empty-ico">🌤</span>
            全部清空，去创建一个新任务吧
          </div>
        )}
        {todo.map((t) => (
          <div key={t.id} className="row">
            <button className="check" disabled={busy === t.id} onClick={() => complete(t)}>
              {busy === t.id ? <span className="spin" /> : '✓'}
            </button>
            <div className="row-main">
              <div className="row-title">{t.title}</div>
              <div className="row-sub">
                {(DOMAINS[t.domain] || DOMAINS.efficiency).label} · {fmtDay(t.due_date)} · +{t.xp_reward} XP
                {t.goal_id ? ` · 关联目标 #${t.goal_id}` : ''}
              </div>
            </div>
            <span className={`tag prio-${t.priority}`}>{PRIORITY_LABEL[t.priority]}</span>
            <button className="btn btn-ghost btn-xs" onClick={() => removeTask(t)} title="删除">
              ✕
            </button>
          </div>
        ))}
      </div>

      <DayPlanPanel onActivity={refresh} />

      {done.length > 0 && (
        <>
          <div className="section-title">已完成 · {done.length}</div>
          <div className="card" style={{ padding: 10 }}>
            {done.slice(0, 8).map((t) => (
              <div key={t.id} className="row" style={{ opacity: 0.62 }}>
                <span className="check on">✓</span>
                <div className="row-main">
                  <div className="row-title" style={{ textDecoration: 'line-through' }}>
                    {t.title}
                  </div>
                  <div className="row-sub">
                    {(DOMAINS[t.domain] || DOMAINS.efficiency).label} · +{t.xp_reward} XP
                  </div>
                </div>
              </div>
            ))}
          </div>
        </>
      )}

      <Modal open={goalOpen} onClose={() => setGoalOpen(false)} title="新建目标">
        <div className="grid gap-12">
          <div>
            <div className="tiny muted mb-8">目标名称</div>
            <input
              placeholder="例如：30 天掌握 FastAPI"
              value={goalForm.title}
              onChange={(e) => setGoalForm({ ...goalForm, title: e.target.value })}
            />
          </div>
          <div className="grid grid-2" style={{ gap: 12 }}>
            <div>
              <div className="tiny muted mb-8">领域</div>
              <select
                value={goalForm.domain}
                onChange={(e) => setGoalForm({ ...goalForm, domain: e.target.value })}
              >
                {Object.entries(DOMAINS).map(([k, v]) => (
                  <option key={k} value={k}>
                    {v.label}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <div className="tiny muted mb-8">目标日期</div>
              <input
                type="date"
                value={goalForm.target_date}
                onChange={(e) => setGoalForm({ ...goalForm, target_date: e.target.value })}
              />
            </div>
          </div>
          <div>
            <div className="tiny muted mb-8">描述</div>
            <textarea
              rows={3}
              placeholder="这个目标达成时，具体是什么样子？"
              value={goalForm.description}
              onChange={(e) => setGoalForm({ ...goalForm, description: e.target.value })}
            />
          </div>
          <button className="btn btn-primary" onClick={submitGoal}>
            创建目标
          </button>
        </div>
      </Modal>

      <BulkImport open={bulkOpen} onClose={() => setBulkOpen(false)} onDone={load} />

      <Modal open={taskOpen} onClose={() => setTaskOpen(false)} title="新建任务">
        <div className="grid gap-12">
          <div>
            <div className="tiny muted mb-8">任务名称</div>
            <input
              placeholder="例如：完成 FastAPI 接口联调"
              value={taskForm.title}
              onChange={(e) => setTaskForm({ ...taskForm, title: e.target.value })}
            />
          </div>
          <div className="grid grid-2" style={{ gap: 12 }}>
            <div>
              <div className="tiny muted mb-8">领域</div>
              <select
                value={taskForm.domain}
                onChange={(e) => setTaskForm({ ...taskForm, domain: e.target.value })}
              >
                {Object.entries(DOMAINS).map(([k, v]) => (
                  <option key={k} value={k}>
                    {v.label}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <div className="tiny muted mb-8">优先级</div>
              <select
                value={taskForm.priority}
                onChange={(e) => setTaskForm({ ...taskForm, priority: Number(e.target.value) })}
              >
                <option value={1}>P1 紧急重要</option>
                <option value={2}>P2 重要</option>
                <option value={3}>P3 常规</option>
                <option value={4}>P4 有空再做</option>
              </select>
            </div>
          </div>
          <div className="grid grid-2" style={{ gap: 12 }}>
            <div>
              <div className="tiny muted mb-8">关联目标</div>
              <select
                value={taskForm.goal_id}
                onChange={(e) => setTaskForm({ ...taskForm, goal_id: e.target.value })}
              >
                <option value="">不关联</option>
                {goals.map((g) => (
                  <option key={g.id} value={g.id}>
                    {g.title}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <div className="tiny muted mb-8">截止日期</div>
              <input
                type="date"
                value={taskForm.due_date}
                onChange={(e) => setTaskForm({ ...taskForm, due_date: e.target.value })}
              />
            </div>
          </div>
          <div>
            <div className="tiny muted mb-8">XP 奖励</div>
            <input
              type="number"
              min={0}
              max={500}
              value={taskForm.xp_reward}
              onChange={(e) => setTaskForm({ ...taskForm, xp_reward: Number(e.target.value) })}
            />
          </div>
          <button className="btn btn-primary" onClick={submitTask}>
            创建任务
          </button>
        </div>
      </Modal>
    </>
  )
}
