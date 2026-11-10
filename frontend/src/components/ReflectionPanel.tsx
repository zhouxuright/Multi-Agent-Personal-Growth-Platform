import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import type { Reflection } from '../types'
import { useToast } from './Toast'

/**
 * 自我反思面板。
 *
 * 这里展示的不是「AI 有多努力」，而是**它凭什么改自己**：
 * 每个指标都是算出来的，每条经验都挂着对应的问题，每次改动都是一个可回滚的版本。
 */
export default function ReflectionPanel({
  agentCode,
  agentName,
  onActivity,
}: {
  agentCode: string
  agentName: string
  onActivity?: () => void
}) {
  const toast = useToast()
  const [active, setActive] = useState<Reflection | null>(null)
  const [history, setHistory] = useState<Reflection[]>([])
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [days, setDays] = useState(14)
  const [useLlm, setUseLlm] = useState(true)
  const [showHistory, setShowHistory] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const [cur, list] = await Promise.all([
        api.activeReflection(agentCode),
        api.reflections(agentCode, 20),
      ])
      setActive(cur)
      setHistory(list)
    } catch {
      /* 面板加载失败不该打断主流程 */
    } finally {
      setLoading(false)
    }
  }, [agentCode])

  useEffect(() => {
    load()
  }, [load])

  async function run() {
    setBusy(true)
    try {
      const item = await api.runReflection({ agent_code: agentCode, window_days: days, use_llm: useLlm })
      toast(`第 ${item.version} 版经验已生效（${item.lessons.length} 条）`, 'ok')
      await load()
      onActivity?.()
    } catch (e: any) {
      toast(e.message || '反思失败', 'err')
    } finally {
      setBusy(false)
    }
  }

  async function rollback(id: number) {
    setBusy(true)
    try {
      const item = await api.rollbackReflection(id)
      toast(item ? `已回滚到第 ${item.version} 版` : '已回滚', 'ok')
      await load()
      onActivity?.()
    } catch (e: any) {
      toast(e.message || '回滚失败', 'err')
    } finally {
      setBusy(false)
    }
  }

  if (loading) {
    return (
      <div className="refl-loading">
        <span className="spin" />
      </div>
    )
  }

  return (
    <div className="refl-wrap">
      <div className="refl-intro">
        {agentName} 会定期回头看自己的执行记录：工具调用失败在哪、哪些回答被点「没用」、
        判断事后被判定错了多少。算出来的问题会写成「经验」，注入它下一轮的提示词。
        <b>经验是版本化的，随时可以退回上一版。</b>
      </div>

      <div className="refl-controls">
        <label className="refl-field">
          <span>窗口</span>
          <select value={days} onChange={(e) => setDays(Number(e.target.value))}>
            <option value={7}>7 天</option>
            <option value={14}>14 天</option>
            <option value={30}>30 天</option>
            <option value={90}>90 天</option>
          </select>
        </label>
        <label className="refl-check" title="关掉则完全用规则提炼，不调用 LLM">
          <input type="checkbox" checked={useLlm} onChange={(e) => setUseLlm(e.target.checked)} />
          LLM 润色
        </label>
        <button className="btn btn-primary btn-sm" onClick={run} disabled={busy}>
          {busy ? <span className="spin" /> : '开始反思'}
        </button>
      </div>

      {!active && (
        <div className="refl-empty">
          还没有反思记录。点「开始反思」让它看一遍自己的表现——样本少于 5 条时只会报告数据，不会硬写经验。
        </div>
      )}

      {active && (
        <>
          <div className="refl-metrics">
            {active.findings.map((f) => (
              <div key={f.key} className={`refl-metric lv-${f.level}`}>
                <div className="refl-metric-label">{f.label}</div>
                <div className="refl-metric-value">{f.value}</div>
              </div>
            ))}
          </div>

          <div className="refl-lessons">
            <div className="refl-lessons-head">
              <b>当前生效的经验</b>
              <span className="tiny dim">
                第 {active.version} 版 · 样本 {active.sample_size} 条 ·{' '}
                {active.engine === 'llm' ? 'LLM 提炼' : '规则提炼'}
              </span>
            </div>
            {active.lessons.map((l, i) => (
              <div key={i} className={`refl-lesson k-${l.kind}`}>
                <div className="refl-lesson-text">{l.text}</div>
                {l.evidence && <div className="refl-lesson-ev">依据：{l.evidence}</div>}
              </div>
            ))}
          </div>
        </>
      )}

      {history.length > 0 && (
        <div className="refl-history">
          <button className="refl-history-toggle" onClick={() => setShowHistory((v) => !v)}>
            {showHistory ? '收起历史版本' : `查看历史版本（${history.length}）`}
          </button>
          {showHistory && (
            <div className="refl-versions">
              {history.map((r) => (
                <div key={r.id} className={`refl-ver st-${r.status}`}>
                  <div className="refl-ver-main">
                    <span className="refl-ver-tag">v{r.version}</span>
                    <span className="refl-ver-meta">
                      {new Date(r.created_at).toLocaleString('zh-CN', { hour12: false })} ·{' '}
                      {r.window_days} 天窗口 · {r.lessons.length} 条经验
                    </span>
                    <span className={`refl-ver-status st-${r.status}`}>
                      {r.status === 'active' ? '生效中' : r.status === 'superseded' ? '已被新版替代' : '已回滚'}
                    </span>
                  </div>
                  {r.status === 'active' && history.length > 1 && (
                    <button className="btn btn-ghost btn-xs" onClick={() => rollback(r.id)} disabled={busy}>
                      回滚
                    </button>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
