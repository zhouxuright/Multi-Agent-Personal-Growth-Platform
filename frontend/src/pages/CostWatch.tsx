import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import type { CostRecentRow, CostSummary } from '../types'
import { useToast } from '../components/Toast'

const WINDOWS = [1, 7, 30]

function money(v: number): string {
  if (v === 0) return '¥0'
  if (v < 0.01) return `¥${v.toFixed(5)}`
  return `¥${v.toFixed(3)}`
}

function num(v: number): string {
  return v >= 10000 ? `${(v / 10000).toFixed(1)} 万` : String(v)
}

function pct(v: number): string {
  return `${(v * 100).toFixed(1)}%`
}

function rateClass(v: number): string {
  // 降级率是「坏指标」，越高越差，所以判定方向和准确率相反
  return v <= 0.01 ? 'good' : v <= 0.1 ? 'fair' : 'bad'
}

export default function CostWatch() {
  const toast = useToast()
  const [days, setDays] = useState(7)
  const [data, setData] = useState<CostSummary | null>(null)
  const [recent, setRecent] = useState<CostRecentRow[]>([])
  const [busy, setBusy] = useState(false)

  const load = useCallback(
    async (d: number) => {
      setBusy(true)
      try {
        const [s, r] = await Promise.all([api.costSummary(d), api.costRecent(20)])
        setData(s)
        setRecent(r)
      } catch (e: any) {
        toast(e.message || '加载失败', 'err')
      } finally {
        setBusy(false)
      }
    },
    [toast],
  )

  useEffect(() => {
    load(days)
  }, [load, days])

  const t = data?.total
  const maxCost = Math.max(...(data?.trend.map((x) => x.cost) ?? [0]), 0.000001)

  return (
    <div className="cw">
      <div className="cw-hero">
        <div>
          <div className="cw-hero-title">这个系统跑起来要花多少钱</div>
          <div className="cw-hero-sub">
            顺带盯一个更重要的指标：<b>降级率</b>。模型超时后会静默退回规则引擎，
            接口照样 200，但建议质量已经掉了一档——这是唯一能看见它的地方。
          </div>
        </div>
        <div className="cw-windows">
          {WINDOWS.map((d) => (
            <button
              key={d}
              className={`sim-domain ${days === d ? 'on' : ''}`}
              onClick={() => setDays(d)}
            >
              近 {d} 天
            </button>
          ))}
        </div>
      </div>

      {!data && busy && <div className="skeleton" style={{ height: 220 }} />}

      {data && t && (
        <>
          <div className="grid grid-4" style={{ gap: 12 }}>
            <div className="card sim-kpi">
              <div className="sim-kpi-label">总花费</div>
              <div className="sim-kpi-value">{money(t.cost)}</div>
              <div className="sim-kpi-foot">
                {t.runs} 次调用 · 单次 {money(t.cost_per_run)}
              </div>
            </div>
            <div className="card sim-kpi">
              <div className="sim-kpi-label">Token 消耗</div>
              <div className="sim-kpi-value">{num(t.tokens)}</div>
              <div className="sim-kpi-foot">
                入 {num(t.tokens_in)} · 出 {num(t.tokens_out)}
              </div>
            </div>
            <div className="card sim-kpi">
              <div className="sim-kpi-label">降级率</div>
              <div className={`sim-kpi-value ${rateClass(t.degrade_rate)}`}>
                {pct(t.degrade_rate)}
              </div>
              <div className="sim-kpi-foot">
                {t.degraded} 次尝试失败后退回规则
              </div>
            </div>
            <div className="card sim-kpi">
              <div className="sim-kpi-label">延迟 P95</div>
              <div className="sim-kpi-value">
                {t.p95_latency}
                <small>ms</small>
              </div>
              <div className="sim-kpi-foot">平均 {t.avg_latency}ms · 模型参与率 {pct(t.llm_rate)}</div>
            </div>
          </div>

          <div className="card mt-16">
            <div className="card-head">
              <div>
                <div className="card-title">成本曲线</div>
                <div className="card-desc">
                  按天看。柱高是当天花费，柱顶数字是调用次数
                </div>
              </div>
            </div>
            {data.trend.length === 0 && <div className="small muted">这段时间没有调用记录。</div>}
            {data.trend.length === 1 && (
              <div className="small muted">
                这段时间只有 {data.trend[0].day} 一天有调用，所以只有一根柱子。
                等积累几天就能看出趋势了。
              </div>
            )}
            <div className="cw-chart">
              {data.trend.map((row) => (
                <div key={row.day} className="cw-bar-wrap">
                  <div className="cw-bar-num">{money(row.cost)}</div>
                  <div className="cw-bar-track">
                    <i
                      style={{ height: `${Math.max(2, (row.cost / maxCost) * 100)}%` }}
                      className={row.degraded > 0 ? 'warn' : ''}
                    />
                  </div>
                  <div className="cw-bar-day">{row.day}</div>
                  <div className="cw-bar-runs">{row.runs} 次</div>
                </div>
              ))}
            </div>
          </div>

          <div className="grid grid-2 mt-16" style={{ gap: 12 }}>
            <div className="card">
              <div className="card-head">
                <div>
                  <div className="card-title">谁最贵</div>
                  <div className="card-desc">按花费排序。贵但降级率也高的，就是该优化的那个</div>
                </div>
              </div>
              <div className="cw-agents">
                {data.agents.length === 0 && <div className="small muted">没有记录。</div>}
                {data.agents.slice(0, 8).map((a) => (
                  <div key={a.agent_code} className="cw-agent">
                    <div className="cw-agent-name">{a.name}</div>
                    <div className="cw-agent-bar">
                      <i
                        style={{
                          width: `${Math.max(2, (a.cost / Math.max(data.agents[0]?.cost || 1, 0.000001)) * 100)}%`,
                        }}
                      />
                    </div>
                    <div className="cw-agent-cost">
                      {a.cost > 0 ? money(a.cost) : '—'}
                    </div>
                    <div className={`cw-agent-rate ${rateClass(a.degrade_rate)}`}>
                      {a.degraded > 0
                        ? `降级 ${pct(a.degrade_rate)}`
                        : a.cost > 0
                          ? `${a.runs} 次`
                          : `${a.runs} 次 · 未记账`}
                    </div>
                  </div>
                ))}
              </div>
            </div>

            <div className="card">
              <div className="card-head">
                <div>
                  <div className="card-title">引擎分布与降级原因</div>
                  <div className="card-desc">
                    「规则」里有一部分是设计如此（事件触发不调模型），不算降级
                  </div>
                </div>
              </div>
              <div className="cw-engines">
                {Object.entries(data.engines).map(([k, v]) => (
                  <div key={k} className="cw-engine">
                    <span className="cw-engine-name">{k}</span>
                    <div className="cw-engine-bar">
                      <i style={{ width: `${(v / Math.max(t.runs, 1)) * 100}%` }} />
                    </div>
                    <span className="cw-engine-num">
                      {v} · {pct(v / Math.max(t.runs, 1))}
                    </span>
                  </div>
                ))}
              </div>
              {data.degrade_reasons.length > 0 && (
                <>
                  <div className="nav-label mt-16">降级原因</div>
                  {data.degrade_reasons.map((r) => (
                    <div key={r.reason} className="cw-reason">
                      <span>{r.reason}</span>
                      <b>{r.count}</b>
                    </div>
                  ))}
                </>
              )}
              {data.degrade_reasons.length === 0 && (
                <div className="cw-nodown">这段时间没有发生降级。</div>
              )}
            </div>
          </div>

          <div className="card mt-16">
            <div className="card-head">
              <div>
                <div className="card-title">最近调用</div>
                <div className="card-desc">聚合看不出单条异常，排查还是要逐条看</div>
              </div>
            </div>
            <div className="cw-table">
              <div className="cw-tr cw-th">
                <span>时间</span>
                <span>Agent</span>
                <span>引擎</span>
                <span>Token</span>
                <span>花费</span>
                <span>延迟</span>
                <span>状态</span>
              </div>
              {recent.map((r) => (
                <div key={r.id} className={`cw-tr ${r.degraded ? 'bad' : ''}`}>
                  <span className="muted">{r.created_at.slice(5, 16).replace('T', ' ')}</span>
                  <span>{r.name}</span>
                  <span className="muted">{r.engine}</span>
                  <span className="muted">
                    {r.tokens_in + r.tokens_out > 0 ? r.tokens_in + r.tokens_out : '—'}
                  </span>
                  <span>{money(r.cost)}</span>
                  <span className="muted">{r.latency_ms}ms</span>
                  <span>
                    {r.degraded ? (
                      <em className="bad">降级</em>
                    ) : r.engine === 'llm' ? (
                      <em className="good">模型</em>
                    ) : (
                      <em className="muted">规则</em>
                    )}
                  </span>
                </div>
              ))}
            </div>
          </div>

          {data.legacy_blank > 0 && (
            <div className="cw-legacy">
              有 {data.legacy_blank} 条历史记录是「引擎为 llm 但没记 token」——那是加这个字段之前产生的。
              它们的花费按 0 计，所以真实总额会比上面显示的高一点。新记录都是准的。
            </div>
          )}

          <div className="sim-caveat">{data.price_note}</div>
        </>
      )}
    </div>
  )
}
