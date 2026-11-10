import { useEffect, useState } from 'react'
import { api } from '../api'
import type { Plan } from '../types'
import { useToast } from './Toast'

const STATUS_LABEL: Record<string, string> = {
  pending: '待确认',
  executed: '已执行',
  partial: '部分完成',
  failed: '执行失败',
  cancelled: '已取消',
  undone: '已撤销',
  expired: '已过期',
}

export default function PlanCard({
  planId,
  onDone,
}: {
  planId: number
  onDone?: () => void
}) {
  const toast = useToast()
  const [plan, setPlan] = useState<Plan | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    api
      .plan(planId)
      .then(setPlan)
      .catch(() => setPlan(null))
  }, [planId])

  async function execute() {
    setBusy(true)
    try {
      const res = await api.executePlan(planId)
      setPlan(res.plan)
      toast(
        `已执行 ${res.executed} 步` + (res.failed ? `，${res.failed} 步失败` : ''),
        res.failed ? 'err' : 'ok',
      )
      onDone?.()
    } catch (e: any) {
      toast(e.message || '执行失败', 'err')
    } finally {
      setBusy(false)
    }
  }

  async function cancel() {
    setBusy(true)
    try {
      setPlan(await api.cancelPlan(planId))
      toast('已取消，什么都没改', 'ok')
    } catch (e: any) {
      toast(e.message || '取消失败', 'err')
    } finally {
      setBusy(false)
    }
  }

  async function undoAll() {
    setBusy(true)
    try {
      const res = await api.undoPlan(planId)
      toast(`已撤销 ${res.undone} 步`, 'ok')
      setPlan(await api.plan(planId))
      onDone?.()
    } catch (e: any) {
      toast(e.message || '撤销失败', 'err')
    } finally {
      setBusy(false)
    }
  }

  if (!plan) {
    return (
      <div className="plan-card">
        <div className="plan-summary">计划加载中…</div>
      </div>
    )
  }

  return (
    <div className={`plan-card ${plan.status}`}>
      <div className="plan-head">
        <span className="plan-ico">☰</span>
        <span className="plan-title">{plan.title}</span>
        <span className="plan-count">{plan.steps.length} 步</span>
        <span className={`plan-state ${plan.status}`}>{STATUS_LABEL[plan.status] || plan.status}</span>
      </div>

      {plan.summary && <div className="plan-summary">{plan.summary}</div>}

      <ol className="plan-steps">
        {plan.steps.map((step, index) => {
          const undone = plan.status === 'undone'
          const mark = undone ? '↺' : step.ok === true ? '✓' : step.ok === false ? '✕' : index + 1
          const cls = undone ? 'undone' : step.ok === true ? 'ok' : step.ok === false ? 'err' : ''
          return (
            <li key={index} className={`plan-step ${cls}`}>
              <span className="plan-step-no">{mark}</span>
              <div className="plan-step-body">
                <div className="plan-step-desc">{step.desc}</div>
                <div className="plan-step-meta">
                  <code>{step.tool}</code>
                  {step.summary && <span className="plan-step-result">{step.summary}</span>}
                </div>
              </div>
            </li>
          )
        })}
      </ol>

      {plan.status === 'pending' && (
        <div className="plan-actions">
          <button className="btn btn-primary btn-xs" onClick={execute} disabled={busy}>
            {busy ? '执行中…' : `确认执行 ${plan.steps.length} 步`}
          </button>
          <button className="btn btn-ghost btn-xs" onClick={cancel} disabled={busy}>
            取消
          </button>
          <span className="plan-hint">确认前不会改动任何数据</span>
        </div>
      )}

      {(plan.status === 'executed' || plan.status === 'partial') && (
        <div className="plan-actions">
          <button className="btn btn-ghost btn-xs" onClick={undoAll} disabled={busy}>
            {busy ? '撤销中…' : '全部撤销'}
          </button>
        </div>
      )}
    </div>
  )
}
