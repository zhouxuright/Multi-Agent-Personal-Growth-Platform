import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import type { MemoryHealth } from '../types'
import { useToast } from './Toast'

function scoreClass(score: number) {
  if (score >= 80) return 'good'
  if (score >= 50) return 'warn'
  return 'bad'
}

export default function MemoryHealthPanel({ onChanged }: { onChanged?: () => void }) {
  const toast = useToast()
  const [data, setData] = useState<MemoryHealth | null>(null)
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState('')

  const load = useCallback(async () => {
    try {
      setData(await api.memoryHealth())
    } catch {
      // 体检失败不该挡住记忆页的正常使用，静默即可
    }
  }, [])

  useEffect(() => {
    load()
  }, [load])

  async function act(
    key: string,
    body: { action: string; keep_id?: number; drop_ids?: number[]; merged?: string },
    label: string,
  ) {
    setBusy(key)
    try {
      const res = await api.resolveMemory(body)
      toast(`${label}${res.archived ? ` · 归档 ${res.archived} 条` : ''}`, 'ok')
      await load()
      onChanged?.()
    } catch (e: any) {
      toast(e.message || '处理失败', 'err')
    } finally {
      setBusy('')
    }
  }

  async function cleanupAll(scope: 'noise' | 'snapshot') {
    setBusy(scope)
    try {
      const res = await api.cleanupMemories(scope)
      const label = scope === 'noise' ? '噪声记忆' : '旧进度快照'
      toast(`已归档 ${res.archived} 条${label}`, 'ok')
      await load()
      onChanged?.()
    } catch (e: any) {
      toast(e.message || '清理失败', 'err')
    } finally {
      setBusy('')
    }
  }

  if (!data) return null

  const issues =
    data.conflicts.length + data.duplicates.length + data.snapshots.length + data.noise.length

  return (
    <div className={`mh-card ${scoreClass(data.health_score)}`}>
      <div className="mh-head" onClick={() => setOpen((v) => !v)}>
        <span className="mh-score">{data.health_score}</span>
        <div className="mh-title-wrap">
          <div className="mh-title">记忆体检</div>
          <div className="mh-sub">
            {data.summary}
            {data.archived > 0 && ` · 已归档 ${data.archived} 条`}
          </div>
        </div>
        <span className="mh-toggle">{open ? '收起' : issues ? '查看' : '正常'}</span>
      </div>

      {open && (
        <div className="mh-body">
          {data.conflicts.length > 0 && (
            <div className="mh-sec">
              <div className="mh-sec-head">
                互相矛盾 <span className="mh-count">{data.conflicts.length}</span>
                <span className="mh-hint">留着会让 Agent 前后判断不一致，建议只留一条</span>
              </div>
              {data.conflicts.map((c) => (
                <div className="mh-conflict" key={`${c.a.id}-${c.b.id}`}>
                  <div className="mh-reason">{c.reason}</div>
                  {[c.a, c.b].map((m) => (
                    <div className="mh-side" key={m.id}>
                      <div className="mh-side-text">{m.content}</div>
                      <button
                        className="btn btn-ghost btn-xs"
                        disabled={!!busy}
                        onClick={() =>
                          act(
                            `keep-${m.id}`,
                            {
                              action: 'keep',
                              keep_id: m.id,
                              drop_ids: [c.a.id, c.b.id],
                            },
                            '已保留这一条',
                          )
                        }
                      >
                        保留这条
                      </button>
                    </div>
                  ))}
                  <div className="mh-row-actions">
                    <button
                      className="btn btn-ghost btn-xs"
                      disabled={!!busy}
                      onClick={() =>
                        act(
                          `merge-${c.a.id}`,
                          {
                            action: 'merge',
                            keep_id: c.a.id,
                            drop_ids: [c.b.id],
                          },
                          '已合并成一条',
                        )
                      }
                    >
                      合并成一条
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}

          {data.duplicates.length > 0 && (
            <div className="mh-sec">
              <div className="mh-sec-head">
                重复记忆 <span className="mh-count">{data.duplicates.length}</span>
                <span className="mh-hint">同一件事记了多遍，会挤占每次对话的记忆名额</span>
              </div>
              {data.duplicates.map((g) => (
                <div className="mh-dup" key={g.keep.id}>
                  <div className="mh-dup-main">{g.keep.content}</div>
                  <div className="mh-dup-meta">
                    <span className="mh-sim">共 {g.size} 条 · 相似度 {Math.round(g.similarity * 100)}%</span>
                    <button
                      className="btn btn-ghost btn-xs"
                      disabled={!!busy}
                      onClick={() =>
                        act(
                          `dup-${g.keep.id}`,
                          {
                            action: 'keep',
                            keep_id: g.keep.id,
                            drop_ids: g.drops.map((d) => d.id),
                          },
                          '已归档重复项',
                        )
                      }
                    >
                      保留这条 · 归档其余 {g.drops.length} 条
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}

          {data.snapshots.length > 0 && (
            <div className="mh-sec">
              <div className="mh-sec-head">
                进度快照 <span className="mh-count">{data.snapshots.length}</span>
                <span className="mh-hint">同一件事的历次快照，留最新一条就够</span>
              </div>
              {data.snapshots.map((g) => (
                <div className="mh-dup" key={g.keep.id}>
                  <div className="mh-dup-main">{g.keep.content}</div>
                  <div className="mh-dup-meta">
                    <span className="mh-sim">共 {g.size} 条 · 上面这条最新</span>
                    <button
                      className="btn btn-ghost btn-xs"
                      disabled={!!busy}
                      onClick={() =>
                        act(
                          `snap-${g.keep.id}`,
                          {
                            action: 'keep',
                            keep_id: g.keep.id,
                            drop_ids: g.drops.map((d) => d.id),
                          },
                          '已保留最新快照',
                        )
                      }
                    >
                      保留最新 · 归档旧版 {g.drops.length} 条
                    </button>
                  </div>
                </div>
              ))}
              <div className="mh-row-actions">
                <button
                  className="btn btn-sm"
                  disabled={!!busy}
                  onClick={() => cleanupAll('snapshot')}
                >
                  {busy === 'snapshot' ? '清理中…' : '一键只留每组最新'}
                </button>
              </div>
            </div>
          )}

          {data.noise.length > 0 && (
            <div className="mh-sec">
              <div className="mh-sec-head">
                一次性产出 <span className="mh-count">{data.noise.length}</span>
                <span className="mh-hint">日报、周报这类内容过期即废，不该当长期事实</span>
              </div>
              {data.noise.slice(0, 6).map((n) => (
                <div className="mh-noise" key={n.id}>
                  <div className="mh-noise-text">{n.content}</div>
                  <span className="mh-noise-reason">{n.reason}</span>
                </div>
              ))}
              {data.noise.length > 6 && (
                <div className="mh-more">还有 {data.noise.length - 6} 条同类</div>
              )}
              <div className="mh-row-actions">
                <button className="btn btn-sm" disabled={!!busy} onClick={() => cleanupAll('noise')}>
                  {busy === 'noise' ? '清理中…' : `一键归档全部 ${data.noise.length} 条`}
                </button>
                <span className="mh-hint">归档不是删除，之后还能在数据库里找回</span>
              </div>
            </div>
          )}

          {issues === 0 && <div className="mh-clean">没有发现重复、矛盾、过期快照或噪声，记忆库是干净的。</div>}
        </div>
      )}
    </div>
  )
}
