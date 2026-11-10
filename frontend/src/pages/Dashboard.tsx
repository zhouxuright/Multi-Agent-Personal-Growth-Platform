import { useState } from 'react'
import {
  Area,
  AreaChart,
  PolarAngleAxis,
  PolarGrid,
  Radar,
  RadarChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { api } from '../api'
import type { Agent, Overview, RouteResult, Task } from '../types'
import { PRIORITY_LABEL } from '../types'
import { Drawer, StatCard } from '../components/ui'
import ChatPanel from '../components/ChatPanel'
import Markdown from '../components/Markdown'
import { useToast } from '../components/Toast'
import { EVENT_COLOR, EVENT_ICON, fmtDay, fmtTime, greeting } from '../utils'

const tooltipStyle = {
  background: '#12121e',
  border: '1px solid rgba(255,255,255,0.12)',
  borderRadius: 10,
  fontSize: 12,
  color: '#eef0f6',
  padding: '8px 12px',
}

export default function Dashboard({
  data,
  refresh,
  onGoAgents,
}: {
  data: Overview
  refresh: () => void
  onGoAgents: () => void
}) {
  const toast = useToast()
  const [busy, setBusy] = useState<number | null>(null)
  const [cmd, setCmd] = useState('')
  const [routing, setRouting] = useState(false)
  const [routeResult, setRouteResult] = useState<RouteResult | null>(null)
  const [chatAgent, setChatAgent] = useState<Agent | null>(null)
  // 从分派卡片的追问按钮跳进对话面板时，带一句现成的问题过去
  const [pendingQ, setPendingQ] = useState<string | null>(null)

  async function sendRoute() {
    const text = cmd.trim()
    if (!text || routing) return
    setRouting(true)
    try {
      const res = await api.route(text)
      setRouteResult(res)
      setCmd('')
      refresh()
    } catch (e: any) {
      toast(e.message || '分派失败', 'err')
    } finally {
      setRouting(false)
    }
  }

  function continueChat() {
    if (!routeResult) return
    const agent = data.agents.find((a) => a.code === routeResult.agent_code)
    if (agent) setChatAgent(agent)
  }

  const radarData = data.radar.map((r) => ({ subject: r.label, score: r.score, fullMark: 100 }))
  const avg = Math.round(data.radar.reduce((s, r) => s + r.score, 0) / (data.radar.length || 1))

  async function complete(t: Task) {
    setBusy(t.id)
    try {
      const res = await api.completeTask(t.id)
      toast(`完成任务 +${res.xp_gained} XP${res.level_up ? ` · 升级到 Lv.${res.new_level}！` : ''}`, 'ok')
      refresh()
    } catch (e: any) {
      toast(e.message || '操作失败', 'err')
    } finally {
      setBusy(null)
    }
  }

  return (
    <>
      <div className="cmd-bar">
        <span style={{ fontSize: 15, flexShrink: 0 }}>✨</span>
        <input
          placeholder="说一句话，自动分派给合适的 Agent：我这周总是熬夜，怎么办？"
          value={cmd}
          onChange={(e) => setCmd(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') sendRoute()
          }}
        />
        <button className="btn btn-primary btn-sm" onClick={sendRoute} disabled={routing}>
          {routing ? <span className="spin" /> : '分派'}
        </button>
      </div>

      {routeResult && (
        <div className="route-card">
          <div className="route-head">
            <div className="agent-ava" style={{ background: `${routeResult.color}22` }}>
              {routeResult.emoji}
            </div>
            <div style={{ flex: 1, minWidth: 0 }}>
              <div className="flex items-center gap-8 wrap">
                <span className="bold small">{routeResult.agent_name}</span>
                <span className="tiny dim">· {routeResult.agent_role}</span>
                <span className="route-tag">
                  {routeResult.method === 'llm'
                    ? '模型路由'
                    : routeResult.method === 'rule'
                      ? '规则路由'
                      : '默认分派'}
                </span>
              </div>
              <div className="tiny dim truncate mt-4">{routeResult.reason}</div>
            </div>
            <button className="btn btn-ghost btn-xs" onClick={continueChat}>
              继续追问 →
            </button>
            <button className="btn btn-ghost btn-xs" onClick={() => setRouteResult(null)}>
              ✕
            </button>
          </div>
          <Markdown text={routeResult.reply.content} />
          {routeResult.suggestions && routeResult.suggestions.length > 0 && (
            <div className="chat-chips route-chips">
              {routeResult.suggestions.map((q) => (
                <button
                  key={q}
                  className="chip"
                  onClick={() => {
                    setPendingQ(q)
                    continueChat()
                  }}
                >
                  {q}
                </button>
              ))}
            </div>
          )}
        </div>
      )}

      <div className="grid grid-4">
        <StatCard
          icon="✦"
          label="当前等级"
          value={`Lv.${data.level.level}`}
          foot={
            <span>
              {data.level.level_name} · {data.level.xp_in_level}/{data.level.xp_for_next} XP
            </span>
          }
          accent="#a78bfa"
        />
        <StatCard
          icon="🔥"
          label="连续活跃"
          value={data.streak}
          unit="天"
          foot={<span>打卡 / 任务 / 日志 任一即算活跃</span>}
          accent="#fbbf24"
        />
        <StatCard
          icon="◎"
          label="今日焦点分"
          value={data.today.focus_score}
          unit="/100"
          foot={
            <div className="mt-4">
              <div className="bar sm">
                <i style={{ width: `${data.today.focus_score}%` }} />
              </div>
            </div>
          }
          accent="#22d3ee"
        />
        <StatCard
          icon="◐"
          label="今日习惯"
          value={`${data.today.habits_done}/${data.today.habits_total}`}
          foot={<span>完成 {data.today.tasks_done} 个任务 · 五维均分 {avg}</span>}
          accent="#34d399"
        />
      </div>

      <div className="grid grid-main mt-16">
        <div className="card">
          <div className="card-head">
            <div>
              <div className="card-title">五维能力雷达</div>
              <div className="card-desc">由任务完成率、目标进度、习惯达成率实时计算</div>
            </div>
            <span className="pill">均分 {avg}</span>
          </div>
          <div style={{ height: 268 }}>
            <ResponsiveContainer width="100%" height="100%">
              <RadarChart data={radarData} outerRadius="72%">
                <PolarGrid stroke="rgba(255,255,255,0.09)" />
                <PolarAngleAxis
                  dataKey="subject"
                  tick={{ fill: '#9aa0b8', fontSize: 12 }}
                />
                <Radar
                  dataKey="score"
                  stroke="#8b6dff"
                  fill="#7c5cff"
                  fillOpacity={0.32}
                  strokeWidth={2}
                />
                <Tooltip contentStyle={tooltipStyle} />
              </RadarChart>
            </ResponsiveContainer>
          </div>
          <div className="flex wrap gap-12" style={{ marginTop: 4 }}>
            {data.radar.map((r) => (
              <div key={r.domain} className="flex items-center gap-6 tiny muted">
                <span className="dot" style={{ background: r.color }} />
                {r.label}
                <span className="bold" style={{ color: r.color }}>
                  {r.score}
                </span>
              </div>
            ))}
          </div>
        </div>

        <div className="card">
          <div className="card-head">
            <div>
              <div className="card-title">Agent 团队</div>
              <div className="card-desc">5 位领域 Agent 实时待命</div>
            </div>
            <button className="btn btn-ghost btn-xs" onClick={onGoAgents}>
              查看全部 →
            </button>
          </div>
          {data.agents.map((a) => (
            <div key={a.code} className="row" style={{ padding: '9px 10px' }}>
              <div
                className="agent-ava"
                style={{ width: 32, height: 32, fontSize: 15, borderRadius: 10 }}
              >
                {a.emoji}
              </div>
              <div className="row-main">
                <div className="row-title" style={{ fontSize: 12.5 }}>
                  {a.name}
                  <span className="dim" style={{ fontWeight: 400 }}>
                    {' '}
                    · {a.role}
                  </span>
                </div>
                <div className="row-sub">
                  已执行 {a.total_runs} 次 · {a.enabled ? '在线' : '休眠'}
                </div>
              </div>
              <span className="dot" style={{ background: a.color, boxShadow: `0 0 8px ${a.color}` }} />
            </div>
          ))}
        </div>
      </div>

      <div className="grid grid-main mt-16">
        <div className="card">
          <div className="card-head">
            <div>
              <div className="card-title">今日焦点任务</div>
              <div className="card-desc">按优先级与截止时间自动排序</div>
            </div>
            <span className="pill">{data.top_tasks.length} 项待办</span>
          </div>
          {data.top_tasks.length === 0 && (
            <div className="empty">
              <span className="empty-ico">🌤</span>
              待办已清空，今天适合做重要但不紧急的事
            </div>
          )}
          {data.top_tasks.map((t) => (
            <div key={t.id} className="row">
              <button
                className="check"
                disabled={busy === t.id}
                onClick={() => complete(t)}
                title="标记完成"
              >
                {busy === t.id ? <span className="spin" /> : '✓'}
              </button>
              <div className="row-main">
                <div className="row-title truncate">{t.title}</div>
                <div className="row-sub">
                  {fmtDay(t.due_date)} · +{t.xp_reward} XP
                </div>
              </div>
              <span className={`tag prio-${t.priority}`}>{PRIORITY_LABEL[t.priority]}</span>
            </div>
          ))}
        </div>

        <div className="card">
          <div className="card-head">
            <div>
              <div className="card-title">实时活动流</div>
              <div className="card-desc">Agent 与你的每一次协作都被记录</div>
            </div>
          </div>
          <div style={{ maxHeight: 320, overflowY: 'auto', marginRight: -6, paddingRight: 6 }}>
            {data.recent_events.slice(0, 9).map((e) => (
              <div key={e.id} className="flex gap-10" style={{ padding: '7px 0' }}>
                <div
                  style={{
                    width: 22,
                    height: 22,
                    borderRadius: 7,
                    display: 'grid',
                    placeItems: 'center',
                    fontSize: 10,
                    flexShrink: 0,
                    marginTop: 1,
                    background: `${EVENT_COLOR[e.type] || '#8b90a6'}1f`,
                    color: EVENT_COLOR[e.type] || '#8b90a6',
                  }}
                >
                  {EVENT_ICON[e.type] || '·'}
                </div>
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div className="small truncate" style={{ color: '#d7dae6' }}>
                    {e.title}
                  </div>
                  <div className="tiny dim">
                    {fmtTime(e.created_at)} · {e.source}
                  </div>
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>

      <div className="grid grid-2 mt-16">
        <div className="card">
          <div className="card-head">
            <div>
              <div className="card-title">近 7 天成长曲线</div>
              <div className="card-desc">XP 累积与任务产出</div>
            </div>
          </div>
          <div style={{ height: 190 }}>
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={data.weekly} margin={{ top: 6, right: 6, left: -22, bottom: 0 }}>
                <defs>
                  <linearGradient id="xpFill" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stopColor="#7c5cff" stopOpacity={0.45} />
                    <stop offset="100%" stopColor="#7c5cff" stopOpacity={0.02} />
                  </linearGradient>
                </defs>
                <XAxis
                  dataKey="day"
                  tick={{ fill: '#6b7089', fontSize: 10 }}
                  axisLine={false}
                  tickLine={false}
                />
                <YAxis tick={{ fill: '#6b7089', fontSize: 10 }} axisLine={false} tickLine={false} />
                <Tooltip contentStyle={tooltipStyle} />
                <Area
                  type="monotone"
                  dataKey="xp"
                  stroke="#8b6dff"
                  strokeWidth={2}
                  fill="url(#xpFill)"
                  name="XP"
                />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        </div>

        <div
          className="card"
          style={{
            display: 'flex',
            flexDirection: 'column',
            justifyContent: 'space-between',
            background:
              'linear-gradient(150deg, rgba(124,92,255,0.16), rgba(34,211,238,0.06) 60%, rgba(255,255,255,0.02))',
            borderColor: 'rgba(124,92,255,0.22)',
          }}
        >
          <div>
            <div className="flex items-center gap-8 muted tiny" style={{ letterSpacing: 1 }}>
              {greeting()}，{data.user.name}
            </div>
            <div
              style={{
                fontSize: 20,
                fontWeight: 700,
                letterSpacing: -0.5,
                marginTop: 10,
                lineHeight: 1.5,
              }}
            >
              「{data.quote}」
            </div>
          </div>
          <div>
            <div className="flex items-center justify-between tiny muted mb-8">
              <span>距离 Lv.{data.level.level + 1} 还差</span>
              <span className="bold" style={{ color: '#c4b5fd' }}>
                {data.level.xp_for_next - data.level.xp_in_level} XP
              </span>
            </div>
            <div className="bar">
              <i style={{ width: `${data.level.progress}%` }} />
            </div>
            <div className="tiny dim mt-12">
              {data.llm_enabled
                ? '🧠 大模型推理已启用'
                : '⚙️ 规则引擎运行中（配置 LLM_API_KEY 可升级为大模型推理）'}
            </div>
          </div>
        </div>
      </div>

      <Drawer open={!!chatAgent} onClose={() => setChatAgent(null)}>
        {chatAgent && (
          <>
            <div className="drawer-head">
              <div className="agent-ava" style={{ background: `${chatAgent.color}22` }}>
                {chatAgent.emoji}
              </div>
              <div style={{ flex: 1, minWidth: 0 }}>
                <div className="agent-name">{chatAgent.name}</div>
                <div className="agent-role">{chatAgent.role} · 由全局指令分派</div>
              </div>
              <button className="btn btn-ghost btn-xs" onClick={() => setChatAgent(null)}>
                ✕
              </button>
            </div>
            <div className="drawer-body chat-body">
              <ChatPanel
                agent={chatAgent}
                onActivity={refresh}
                initialConversationId={routeResult?.conversation_id}
                initialQuestion={pendingQ}
              />
            </div>
          </>
        )}
      </Drawer>
    </>
  )
}
