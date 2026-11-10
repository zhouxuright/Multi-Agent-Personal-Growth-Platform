import { useState } from 'react'
import { api } from '../api'
import type { ActionChoice, AgentAction } from '../types'
import { AGENT_META } from '../types'
import { openConversation } from '../utils'
import PlanCard from './PlanCard'
import { useToast } from './Toast'

const TOOL_ICON: Record<string, string> = {
  create_task: '＋',
  complete_task: '✓',
  reschedule_task: '⟳',
  set_priority: '⇅',
  checkin_habit: '◉',
  create_journal: '✎',
  list_tasks: '☰',
  weekly_stats: '▤',
  remember: '◈',
  handoff: '⇢',
}

export default function ActionCard({
  action,
  onChanged,
}: {
  action: AgentAction
  onChanged?: () => void
}) {
  const [item, setItem] = useState<AgentAction>(action)
  const [busy, setBusy] = useState(false)
  const toast = useToast()

  const undoable = item.undoable && !item.undone && item.run_id != null && item.index != null

  async function undo() {
    if (item.run_id == null || item.index == null) return
    setBusy(true)
    try {
      const res = await api.undoAction(item.run_id, item.index)
      setItem({ ...item, undone: true, undoable: false, summary: res.summary })
      toast(res.summary || '已撤销', 'ok')
      onChanged?.()
    } catch (e: any) {
      toast(e.message || '撤销失败', 'err')
    } finally {
      setBusy(false)
    }
  }

  const state = item.undone ? 'undone' : item.ok ? 'ok' : 'err'

  // 匹配到多个候选：不猜，让用户点一下就把事情办了
  async function pick(choice: ActionChoice) {
    setBusy(true)
    try {
      const idKey = item.name === 'checkin_habit' ? 'habit_id' : 'task_id'
      const args: Record<string, unknown> = { ...item.args, [idKey]: choice.id }
      delete args.title
      delete args.name
      const res = await api.runTool(item.name, args)
      setItem({ ...res, need_choice: false, options: [] })
      toast(res.summary || '已完成', res.ok ? 'ok' : 'err')
      onChanged?.()
    } catch (e: any) {
      toast(e.message || '执行失败', 'err')
    } finally {
      setBusy(false)
    }
  }

  // 计划卡：Agent 先列步骤，用户点了才执行
  if (item.name === 'propose_plan') {
    const planId = Number((item.after as Record<string, unknown> | null)?.plan_id || 0)
    if (planId > 0) return <PlanCard planId={planId} onDone={onChanged} />
  }

  if (item.need_choice && (item.options?.length || 0) > 0) {
    return (
      <div className="act-card choice">
        <div className="act-head">
          <span className="act-ico">{TOOL_ICON[item.name] || '◆'}</span>
          <span className="act-label">{item.label}</span>
          <span className="act-state wait">等你选</span>
        </div>
        <div className="act-summary">{item.summary}</div>
        <div className="act-choices">
          {(item.options || []).map((o) => (
            <button
              key={o.id}
              className="act-choice"
              onClick={() => pick(o)}
              disabled={busy}
            >
              <span className="act-choice-label">{o.label}</span>
              <span className="act-choice-sub">{o.sub}</span>
            </button>
          ))}
        </div>
      </div>
    )
  }

  // 转交卡片单独渲染：显示交给谁 + 一键跳到对方的会话
  if (item.name === 'handoff') {
    const target = String((item.after as Record<string, unknown> | null)?.target || item.args?.target || '')
    const convId = Number((item.after as Record<string, unknown> | null)?.conversation_id || 0)
    const meta = AGENT_META[target]
    return (
      <div className={`act-card handoff ${state}`}>
        <div className="act-head">
          <span className="act-ico">⇢</span>
          <span className="act-label">转交</span>
          <span className={`act-state ${state}`}>
            {state === 'undone' ? '已撤销' : state === 'ok' ? '已转交' : '未成功'}
          </span>
        </div>
        <div className="act-summary">{item.summary}</div>
        {item.ok && meta && convId > 0 && (
          <button className="act-jump" onClick={() => openConversation(target, convId)}>
            <span className="act-jump-ava" style={{ background: `${meta.color}26`, color: meta.color }}>
              {meta.emoji}
            </span>
            <span>
              打开 <b style={{ color: meta.color }}>{meta.name}</b> 的会话
            </span>
            <span className="act-jump-arrow">→</span>
          </button>
        )}
      </div>
    )
  }

  return (
    <div className={`act-card ${state}`}>
      <div className="act-head">
        <span className="act-ico">{TOOL_ICON[item.name] || '◆'}</span>
        <span className="act-label">{item.label}</span>
        <span className={`act-state ${state}`}>
          {state === 'undone' ? '已撤销' : state === 'ok' ? '已执行' : '未成功'}
        </span>
        {undoable && (
          <button className="act-undo" onClick={undo} disabled={busy}>
            {busy ? '撤销中…' : '撤销'}
          </button>
        )}
      </div>
      <div className="act-summary">{item.summary}</div>
    </div>
  )
}
