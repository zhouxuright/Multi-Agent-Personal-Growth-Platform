import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import type { Automation } from '../types'
import { AGENT_META } from '../types'
import { fmtTime } from '../utils'
import Markdown from './Markdown'
import { useToast } from './Toast'

const EXAMPLES = [
  '每周日晚上 8 点帮我复盘这周',
  '每天早上 7 点半提醒我今天最重要的一件事',
  '每个工作日 9 点帮我排今天的优先级',
  '每月 1 号 10 点检查上个月储蓄率',
]

export default function AutomationPanel({ onActivity }: { onActivity?: () => void }) {
  const toast = useToast()
  const [items, setItems] = useState<Automation[]>([])
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [running, setRunning] = useState<number | null>(null)
  const [openResult, setOpenResult] = useState<number | null>(null)

  const load = useCallback(() => {
    api
      .automations()
      .then(setItems)
      .catch(() => setItems([]))
  }, [])

  useEffect(() => {
    load()
  }, [load])

  async function create() {
    const value = text.trim()
    if (value.length < 4) {
      toast('说清楚「什么时候 + 做什么」，例如「每周日晚上 8 点帮我复盘这周」', 'err')
      return
    }
    setBusy(true)
    try {
      const rule = await api.createAutomation({ text: value })
      setText('')
      toast(`已创建 · ${rule.schedule_label} · ${rule.agent_name}`, 'ok')
      load()
      onActivity?.()
    } catch (e: any) {
      toast(e.message || '创建失败', 'err')
    } finally {
      setBusy(false)
    }
  }

  async function toggle(rule: Automation) {
    try {
      await api.updateAutomation(rule.id, { enabled: !rule.enabled })
      load()
    } catch (e: any) {
      toast(e.message || '更新失败', 'err')
    }
  }

  async function runNow(rule: Automation) {
    setRunning(rule.id)
    try {
      const res = await api.runAutomation(rule.id)
      setOpenResult(rule.id)
      toast(res.status === 'success' ? '执行完成，结果已推送到通知' : '执行失败', res.status === 'success' ? 'ok' : 'err')
      load()
      onActivity?.()
    } catch (e: any) {
      toast(e.message || '执行失败', 'err')
    } finally {
      setRunning(null)
    }
  }

  async function remove(rule: Automation) {
    try {
      await api.deleteAutomation(rule.id)
      toast('规则已删除', 'ok')
      load()
    } catch (e: any) {
      toast(e.message || '删除失败', 'err')
    }
  }

  const enabledCount = items.filter((r) => r.enabled).length

  return (
    <div className="card mt-16">
      <div className="card-head">
        <div>
          <div className="card-title">让它到点自己干活</div>
          <div className="card-desc">
            用一句话定规则：说清「什么时候 + 做什么」，系统自动挑最合适的 Agent，到点自己跑，结果进通知中心。
          </div>
        </div>
        <span className="tag tag-soft">
          {items.length ? `${enabledCount}/${items.length} 条在跑` : '还没有规则'}
        </span>
      </div>

      <div className="auto-compose mt-16">
        <input
          className="auto-input"
          value={text}
          placeholder="例如：每周日晚上 8 点帮我复盘这周"
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !busy) create()
          }}
          disabled={busy}
        />
        <button className="btn btn-primary btn-sm" onClick={create} disabled={busy}>
          {busy ? '创建中…' : '创建规则'}
        </button>
      </div>

      {items.length === 0 && (
        <>
          <div className="mem-empty mt-12">
            还没有自定义规则。内置的只有早报、习惯提醒、周报三条，写死在代码里；这里加的规则由你自己定，
            到点会让 Agent 按你的话去做，并把结果推到通知中心。
          </div>
          <div className="auto-examples mt-12">
            <span className="tiny dim">试试：</span>
            {EXAMPLES.map((ex) => (
              <button key={ex} className="auto-example" onClick={() => setText(ex)}>
                {ex}
              </button>
            ))}
          </div>
        </>
      )}

      {items.length > 0 && (
        <div className="auto-list mt-16">
          {items.map((rule) => {
            const meta = AGENT_META[rule.agent_code]
            const isOpen = openResult === rule.id && !!rule.last_output
            return (
              <div key={rule.id} className={`auto-item ${rule.enabled ? '' : 'off'}`}>
                <div className="auto-main">
                  <span
                    className="auto-ava"
                    style={{ background: `${meta?.color || '#8b90a6'}22`, color: meta?.color || '#8b90a6' }}
                  >
                    {meta?.emoji || '◆'}
                  </span>
                  <div className="auto-info">
                    <div className="auto-name">
                      {rule.name}
                      {!rule.enabled && <span className="tag tag-soft auto-off-tag">已暂停</span>}
                    </div>
                    <div className="auto-meta tiny dim">
                      <span className="auto-when">{rule.schedule_label}</span>
                      <span>·</span>
                      <span>{rule.agent_name}</span>
                      {rule.last_run_at && (
                        <>
                          <span>·</span>
                          <span>上次 {fmtTime(rule.last_run_at)}</span>
                        </>
                      )}
                      {rule.run_count > 0 && (
                        <>
                          <span>·</span>
                          <span>跑过 {rule.run_count} 次</span>
                        </>
                      )}
                    </div>
                  </div>
                </div>

                <div className="auto-actions">
                  <button
                    className={`switch ${rule.enabled ? 'on' : ''}`}
                    onClick={() => toggle(rule)}
                    title={rule.enabled ? '暂停' : '启用'}
                  >
                    <i />
                  </button>
                  <button
                    className="btn btn-ghost btn-xs"
                    onClick={() => runNow(rule)}
                    disabled={running === rule.id}
                  >
                    {running === rule.id ? '跑…' : '立即跑'}
                  </button>
                  {rule.last_output && (
                    <button
                      className="btn btn-ghost btn-xs"
                      onClick={() => setOpenResult(isOpen ? null : rule.id)}
                    >
                      {isOpen ? '收起' : '看结果'}
                    </button>
                  )}
                  <button className="btn btn-ghost btn-xs auto-del" onClick={() => remove(rule)}>
                    删除
                  </button>
                </div>

                {isOpen && (
                  <div className="auto-output">
                    <Markdown text={rule.last_output} />
                  </div>
                )}
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
