import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api'
import type { Notification } from '../types'
import Markdown from './Markdown'
import { Drawer } from './ui'
import { useToast } from './Toast'
import { fmtTime } from '../utils'

const TYPE_META: Record<string, { icon: string; label: string; color: string }> = {
  daily_brief: { icon: '🌅', label: '每日简报', color: '#7c5cff' },
  habit_alert: { icon: '🔔', label: '习惯提醒', color: '#fbbf24' },
  weekly_review: { icon: '📊', label: '周度复盘', color: '#22d3ee' },
  insight: { icon: '✦', label: '洞察', color: '#f472b6' },
}

const TRIGGERS: { kind: string; label: string; icon: string }[] = [
  { kind: 'daily_brief', label: '生成今日简报', icon: '🌅' },
  { kind: 'habit_alert', label: '检查习惯缺口', icon: '🔔' },
  { kind: 'weekly_review', label: '生成本周复盘', icon: '📊' },
]

function meta(type: string) {
  return TYPE_META[type] ?? { icon: '✉️', label: type, color: '#8b90a6' }
}

export default function NotificationBell({ onActivity }: { onActivity?: () => void }) {
  const toast = useToast()
  const [open, setOpen] = useState(false)
  const [items, setItems] = useState<Notification[]>([])
  const [unread, setUnread] = useState(0)
  const [loading, setLoading] = useState(false)
  const [expanded, setExpanded] = useState<number | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const timer = useRef<number | null>(null)

  const loadCount = useCallback(async () => {
    try {
      const d = await api.unreadCount()
      setUnread(d.unread)
    } catch {
      /* 后端未就绪时静默 */
    }
  }, [])

  const loadList = useCallback(async () => {
    setLoading(true)
    try {
      const d = await api.notifications(30)
      setItems(d)
    } catch (e: any) {
      toast(e.message || '通知加载失败', 'err')
    } finally {
      setLoading(false)
    }
  }, [toast])

  useEffect(() => {
    loadCount()
    timer.current = window.setInterval(loadCount, 60000)
    return () => {
      if (timer.current) window.clearInterval(timer.current)
    }
  }, [loadCount])

  const openDrawer = () => {
    setOpen(true)
    loadList()
  }

  const markRead = async (n: Notification) => {
    if (n.read) return
    try {
      await api.markRead(n.id)
      setItems((prev) => prev.map((x) => (x.id === n.id ? { ...x, read: true } : x)))
      setUnread((u) => Math.max(0, u - 1))
    } catch (e: any) {
      toast(e.message || '操作失败', 'err')
    }
  }

  const markAll = async () => {
    try {
      const d = await api.markAllRead()
      setItems((prev) => prev.map((x) => ({ ...x, read: true })))
      setUnread(0)
      toast(d.updated > 0 ? `已标记 ${d.updated} 条为已读` : '没有未读通知', 'ok')
    } catch (e: any) {
      toast(e.message || '操作失败', 'err')
    }
  }

  const remove = async (id: number) => {
    try {
      await api.deleteNotification(id)
      const target = items.find((x) => x.id === id)
      setItems((prev) => prev.filter((x) => x.id !== id))
      if (target && !target.read) setUnread((u) => Math.max(0, u - 1))
    } catch (e: any) {
      toast(e.message || '删除失败', 'err')
    }
  }

  const trigger = async (kind: string) => {
    setBusy(kind)
    try {
      const n = await api.triggerNotification(kind, true)
      if (n) {
        setItems((prev) => [n, ...prev])
        setUnread((u) => u + 1)
        setExpanded(n.id)
        toast('Agent 已完成推送', 'ok')
        onActivity?.()
      } else {
        toast('本次没有需要推送的内容', 'info')
      }
    } catch (e: any) {
      toast(e.message || '触发失败', 'err')
    } finally {
      setBusy(null)
    }
  }

  return (
    <>
      <button
        className={`bell ${unread > 0 ? 'has-unread' : ''}`}
        onClick={openDrawer}
        title="Agent 主动推送"
      >
        <span className="bell-ico">🔔</span>
        {unread > 0 && <span className="bell-dot">{unread > 99 ? '99+' : unread}</span>}
      </button>

      <Drawer open={open} onClose={() => setOpen(false)}>
        <div className="drawer-head">
          <div>
            <div className="drawer-title">主动推送</div>
            <div className="small muted">
              {unread > 0 ? `${unread} 条未读 · ` : ''}
              共 {items.length} 条 · Agent 会在你不在时继续工作
            </div>
          </div>
          <button className="btn btn-ghost btn-xs" onClick={() => setOpen(false)}>
            ✕
          </button>
        </div>

        <div className="notif-actions">
          {TRIGGERS.map((t) => (
            <button
              key={t.kind}
              className="btn btn-ghost btn-xs"
              disabled={busy !== null}
              onClick={() => trigger(t.kind)}
            >
              {busy === t.kind ? '生成中…' : `${t.icon} ${t.label}`}
            </button>
          ))}
          <button className="btn btn-ghost btn-xs" onClick={markAll}>
            全部已读
          </button>
        </div>

        <div className="notif-list">
          {loading && items.length === 0 && (
            <>
              <div className="skeleton" style={{ height: 74 }} />
              <div className="skeleton" style={{ height: 74 }} />
            </>
          )}

          {!loading && items.length === 0 && (
            <div className="empty">
              <div className="empty-ico">🌙</div>
              <div className="bold mb-8">暂时没有推送</div>
              <div className="small muted">
                调度器每 5 分钟检查一次，早 8 点生成每日简报，晚 8 点提醒未完成的习惯
              </div>
            </div>
          )}

          {items.map((n) => {
            const m = meta(n.type)
            const isOpen = expanded === n.id
            return (
              <div
                key={n.id}
                className={`notif ${n.read ? '' : 'unread'}`}
                style={{ borderLeftColor: m.color }}
              >
                <div className="notif-head" onClick={() => setExpanded(isOpen ? null : n.id)}>
                  <span className="notif-ico" style={{ background: `${m.color}1f`, color: m.color }}>
                    {m.icon}
                  </span>
                  <div className="notif-main">
                    <div className="notif-title">
                      {!n.read && <span className="notif-pip" style={{ background: m.color }} />}
                      {n.title}
                    </div>
                    <div className="small muted">
                      {m.label} · {fmtTime(n.created_at)}
                      {isOpen ? ' · 收起' : ''}
                    </div>
                  </div>
                  <button
                    className="btn btn-ghost btn-xs"
                    onClick={(e) => {
                      e.stopPropagation()
                      remove(n.id)
                    }}
                    title="删除"
                  >
                    ✕
                  </button>
                </div>

                {isOpen && (
                  <div className="notif-body">
                    <Markdown text={n.content} />
                    {!n.read && (
                      <button className="btn btn-xs mt-12" onClick={() => markRead(n)}>
                        标记已读
                      </button>
                    )}
                  </div>
                )}
              </div>
            )
          })}
        </div>
      </Drawer>
    </>
  )
}
