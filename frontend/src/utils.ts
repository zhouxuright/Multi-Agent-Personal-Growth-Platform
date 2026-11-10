export function greeting(): string {
  const h = new Date().getHours()
  if (h < 5) return '凌晨好'
  if (h < 9) return '早上好'
  if (h < 12) return '上午好'
  if (h < 14) return '中午好'
  if (h < 18) return '下午好'
  if (h < 23) return '晚上好'
  return '夜深了'
}

export function fmtTime(iso: string): string {
  if (!iso) return ''
  const d = new Date(iso)
  const now = new Date()
  const sameDay = d.toDateString() === now.toDateString()
  const hm = `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
  if (sameDay) return `今天 ${hm}`
  const y = new Date(now)
  y.setDate(now.getDate() - 1)
  if (d.toDateString() === y.toDateString()) return `昨天 ${hm}`
  return `${d.getMonth() + 1}/${d.getDate()} ${hm}`
}

export function fmtDay(iso: string | null): string {
  if (!iso) return '无截止'
  const d = new Date(iso)
  const now = new Date()
  const diff = Math.round((d.getTime() - new Date(now.toDateString()).getTime()) / 86400000)
  if (diff === 0) return '今天截止'
  if (diff === 1) return '明天截止'
  if (diff < 0) return `已逾期 ${Math.abs(diff)} 天`
  if (diff <= 7) return `${diff} 天后截止`
  return `${d.getFullYear()}/${d.getMonth() + 1}/${d.getDate()} 截止`
}

export const EVENT_ICON: Record<string, string> = {
  'task.completed': '✓',
  'task.overdue': '!',
  'habit.checkin': '◉',
  'habit.missed': '○',
  'journal.created': '✎',
  'goal.created': '◎',
  'agent.run': '⬢',
  'insight.generated': '✧',
  'message.feedback': '✦',
}

export const EVENT_COLOR: Record<string, string> = {
  'task.completed': '#34d399',
  'task.overdue': '#f87171',
  'habit.checkin': '#7c5cff',
  'habit.missed': '#fbbf24',
  'journal.created': '#f472b6',
  'goal.created': '#22d3ee',
  'agent.run': '#8b90a6',
  'insight.generated': '#f472b6',
  'message.feedback': '#22d3ee',
}

/** 跨页跳转：从任意位置打开某个 Agent 的某条会话（Handoff 卡片用）。 */
export const OPEN_CONV_EVENT = 'lifeos:open-conv'

export interface OpenConvDetail {
  agentCode: string
  conversationId: number
}

export function openConversation(agentCode: string, conversationId: number): void {
  window.dispatchEvent(
    new CustomEvent<OpenConvDetail>(OPEN_CONV_EVENT, { detail: { agentCode, conversationId } }),
  )
}
