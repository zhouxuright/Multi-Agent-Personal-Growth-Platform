import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import type { SimRates, SimResult, SimSolve } from '../types'
import { DOMAINS } from '../types'
import { useToast } from '../components/Toast'

const HORIZONS = [30, 60, 90, 180]

// DOMAINS 是 Record，渲染按钮要数组。顺序按固定声明顺序，别用 Object.entries 的偶然顺序
const DOMAIN_LIST = ['knowledge', 'health', 'efficiency', 'finance', 'mind'].map((key) => ({
  key,
  ...DOMAINS[key],
}))

function pct(v: number | null | undefined): string {
  if (v == null) return '—'
  return `${Math.round(v * 100)}%`
}

function probClass(v: number | null | undefined): string {
  if (v == null) return ''
  return v >= 0.7 ? 'good' : v >= 0.4 ? 'fair' : 'bad'
}

/** 反向求解面板：给目标，要投入。
 *
 * 正向是「多投入会怎样」，那是好奇心；反向才回答决策问题：
 * 「我这个目标现实吗」「要做到得付出多少」。所以这一屏最重要的是
 * **不可达时说清为什么**，而不是硬凑一个数字。 */
function SolvePanel({ horizon, setHorizon }: { horizon: number; setHorizon: (n: number) => void }) {
  const toast = useToast()
  const [domain, setDomain] = useState('knowledge')
  const [target, setTarget] = useState(90)
  const [got, setGot] = useState<SimSolve | null>(null)
  const [busy, setBusy] = useState(false)

  const solve = useCallback(async () => {
    setBusy(true)
    try {
      setGot(await api.simSolve({ domain, target_score: target, horizon_days: horizon }))
    } catch (e: any) {
      toast(e.message || '求解失败', 'err')
    } finally {
      setBusy(false)
    }
  }, [domain, target, horizon, toast])

  useEffect(() => {
    const t = setTimeout(solve, 260)
    return () => clearTimeout(t)
  }, [solve])

  return (
    <div className="sim-split">
      <div className="card sim-controls">
        <div className="card-head">
          <div>
            <div className="card-title">目标</div>
            <div className="card-desc">反着算：要达到这个分数，得付出多少</div>
          </div>
          <button className="btn btn-ghost btn-xs" onClick={solve}>
            重算
          </button>
        </div>

        <div className="sim-field">
          <div className="sim-field-head">
            <span>哪个维度</span>
            <b>{DOMAINS[domain]?.label ?? domain}</b>
          </div>
          <div className="sim-domains">
            {DOMAIN_LIST.map((d) => (
              <button
                key={d.key}
                className={`sim-domain ${domain === d.key ? 'on' : ''}`}
                style={domain === d.key ? { borderColor: d.color, color: d.color } : undefined}
                onClick={() => setDomain(d.key)}
              >
                {d.label}
              </button>
            ))}
          </div>
        </div>

        <label className="sim-field">
          <div className="sim-field-head">
            <span>目标分数</span>
            <b>{target} 分</b>
          </div>
          <input
            type="range"
            min={10}
            max={100}
            step={1}
            value={target}
            onChange={(e) => setTarget(Number(e.target.value))}
          />
          <div className="sim-field-foot">
            当前 {got?.current ?? '—'} 分，天花板 {got?.max_reachable ?? '—'} 分
          </div>
        </label>

        <div className="sim-field">
          <div className="sim-field-head">
            <span>多久之内</span>
            <b>{horizon} 天</b>
          </div>
          <div className="sim-domains">
            {HORIZONS.map((h) => (
              <button
                key={h}
                className={`sim-domain ${horizon === h ? 'on' : ''}`}
                onClick={() => setHorizon(h)}
              >
                {h} 天
              </button>
            ))}
          </div>
        </div>
      </div>

      <div className="sim-output">
        {busy && !got && <div className="skeleton" style={{ height: 220 }} />}
        {got && (
          <>
            <div className={`card solve-verdict ${got.reachable ? 'ok' : 'no'}`}>
              <div className="solve-verdict-head">
                <span className="solve-verdict-badge">{got.reachable ? '可达' : '到不了'}</span>
                <span className="solve-verdict-title">
                  {got.label} {got.current} → {got.target}
                  <em>（差 {got.gap} 分，{got.horizon_days} 天）</em>
                </span>
              </div>
              <div className="solve-verdict-note">{got.note}</div>
            </div>

            {got.required && got.required.by !== '已经达标' && (
              <div className="grid grid-3 mt-16" style={{ gap: 12 }}>
                <div className="card sim-kpi">
                  <div className="sim-kpi-label">每周多做</div>
                  <div className="sim-kpi-value">
                    {got.required.extra_tasks_per_week}
                    <small>个任务</small>
                  </div>
                  <div className="sim-kpi-foot">
                    这段时间累计 {got.required.extra_done_total} 个
                  </div>
                </div>
                <div className="card sim-kpi">
                  <div className="sim-kpi-label">折合每天</div>
                  <div className="sim-kpi-value">
                    {got.required.extra_minutes_per_day}
                    <small>分钟</small>
                  </div>
                  <div className="sim-kpi-foot">
                    和左边是同一笔投入，按 30 分钟 ≈ 1 个任务折算
                  </div>
                </div>
                <div className="card sim-kpi">
                  <div className="sim-kpi-label">分数天花板</div>
                  <div className="sim-kpi-value">
                    {got.max_reachable}
                    <small>分</small>
                  </div>
                  <div className="sim-kpi-foot">
                    {got.max_reachable} 分就是这一维的极限，加多少任务都不会再涨
                  </div>
                </div>
              </div>
            )}

            {got.alternative && (
              <div className="card mt-16 solve-alt">
                <div className="card-title">还有一条路：{got.alternative.by}</div>
                <div className="small muted mt-4">{got.alternative.hint}</div>
              </div>
            )}

            {!got.reachable && got.why_not && (
              <div className="card mt-16 solve-why">
                <div className="card-title">为什么到不了</div>
                <div className="solve-why-body">{got.why_not}</div>
              </div>
            )}

            <div className="sim-caveat">
              分数由「任务完成率 + 目标进度 + 执行密度」三项加权，三项都有上限，
              所以每个维度都有一个天花板。这不是「你不够努力」。
            </div>
          </>
        )}
      </div>
    </div>
  )
}

export default function Simulate() {
  const toast = useToast()
  const [mode, setMode] = useState<'forward' | 'reverse'>('forward')
  const [rates, setRates] = useState<SimRates | null>(null)
  const [result, setResult] = useState<SimResult | null>(null)
  const [busy, setBusy] = useState(false)
  const [minutes, setMinutes] = useState(30)
  const [tasks, setTasks] = useState(2)
  const [horizon, setHorizon] = useState(90)
  const [focus, setFocus] = useState('knowledge')
  // null = 不假设习惯率变化。用 -1 表示「不动」，避免和「目标 0%」混淆
  const [habitTarget, setHabitTarget] = useState(-1)

  const run = useCallback(
    async (opts?: { silent?: boolean }) => {
      if (!opts?.silent) setBusy(true)
      try {
        const got = await api.simRun({
          horizon_days: horizon,
          extra_minutes_per_day: minutes,
          extra_tasks_per_week: tasks,
          habit_rate_target: habitTarget < 0 ? null : habitTarget / 100,
          focus_domain: focus,
        })
        setResult(got)
      } catch (e: any) {
        toast(e.message || '模拟失败', 'err')
      } finally {
        setBusy(false)
      }
    },
    [horizon, minutes, tasks, habitTarget, focus, toast],
  )

  useEffect(() => {
    api
      .simBaseline()
      .then(setRates)
      .catch((e) => toast(e.message || '加载基线失败', 'err'))
  }, [toast])

  // 滑块拖动时连续触发会打爆后端，这里等手停下来再算
  useEffect(() => {
    const t = setTimeout(() => run({ silent: true }), 320)
    return () => clearTimeout(t)
  }, [run])

  const delta = result?.scenario.delta
  const radar = result?.scenario.delta.radar ?? []

  return (
    <div className="sim">
      <div className="sim-hero">
        <div>
          <div className="sim-hero-title">
            {mode === 'forward'
              ? '如果每天多投入一点，三个月后会怎样'
              : '想做到这个分数，得每天多投多少'}
          </div>
          <div className="sim-hero-sub">
            {mode === 'forward' ? (
              <>
                按你近 {rates?.window_days ?? 28} 天的真实速率外推。左边调假设，右边永远有一份
                <b>「什么都不改」的对照组</b>——只看绝对值说明不了任何事，要看差值。
              </>
            ) : (
              <>
                反着算：给一个目标分数，解出需要多少额外投入。
                <b>到不了的时候会说清卡在哪一项</b>——比硬凑一个数字有用得多。
              </>
            )}
          </div>
        </div>
        <div className="sim-rates">
          <div>
            <b>{rates?.xp_per_day ?? '—'}</b>
            <span>XP / 天</span>
          </div>
          <div>
            <b>{rates?.tasks_per_week ?? '—'}</b>
            <span>任务 / 周</span>
          </div>
          <div>
            <b>{Math.round((rates?.habit_rate ?? 0) * 100)}%</b>
            <span>打卡率</span>
          </div>
          <div>
            <b>{rates?.journals_per_week ?? '—'}</b>
            <span>日志 / 周</span>
          </div>
        </div>
      </div>

      <div className="sim-modes">
        <button
          className={`sim-mode ${mode === 'forward' ? 'on' : ''}`}
          onClick={() => setMode('forward')}
        >
          正向：多投入 → 看结果
        </button>
        <button
          className={`sim-mode ${mode === 'reverse' ? 'on' : ''}`}
          onClick={() => setMode('reverse')}
        >
          反向：给目标 → 要投入
        </button>
      </div>

      {mode === 'reverse' ? (
        <SolvePanel horizon={horizon} setHorizon={setHorizon} />
      ) : (
        <div className="sim-split">
        <div className="card sim-controls">
          <div className="card-head">
            <div>
              <div className="card-title">假设</div>
              <div className="card-desc">拖动即时重算</div>
            </div>
            <button className="btn btn-ghost btn-xs" onClick={() => run()}>
              重算
            </button>
          </div>

          <label className="sim-field">
            <div className="sim-field-head">
              <span>每天多投入</span>
              <b>{minutes} 分钟</b>
            </div>
            <input
              type="range"
              min={0}
              max={180}
              step={15}
              value={minutes}
              onChange={(e) => setMinutes(Number(e.target.value))}
            />
            <div className="sim-field-foot">按 30 分钟 ≈ 1 个任务折算成 XP</div>
          </label>

          <label className="sim-field">
            <div className="sim-field-head">
              <span>每周多做</span>
              <b>{tasks} 个任务</b>
            </div>
            <input
              type="range"
              min={0}
              max={14}
              step={1}
              value={tasks}
              onChange={(e) => setTasks(Number(e.target.value))}
            />
          </label>

          <label className="sim-field">
            <div className="sim-field-head">
              <span>打卡率目标</span>
              <b>{habitTarget < 0 ? '不假设' : `${habitTarget}%`}</b>
            </div>
            <input
              type="range"
              min={-1}
              max={100}
              step={5}
              value={habitTarget}
              onChange={(e) => setHabitTarget(Number(e.target.value))}
            />
            <div className="sim-field-foot">只影响有习惯的领域，心智维度看的是日志</div>
          </label>

          <div className="sim-field">
            <div className="sim-field-head">
              <span>精力投向</span>
              <b>{DOMAINS[focus]?.label ?? focus}</b>
            </div>
            <div className="sim-domains">
              {DOMAIN_LIST.map((d) => (
                <button
                  key={d.key}
                  className={`sim-domain ${focus === d.key ? 'on' : ''}`}
                  style={focus === d.key ? { borderColor: d.color, color: d.color } : undefined}
                  onClick={() => setFocus(d.key)}
                >
                  {d.label}
                </button>
              ))}
            </div>
            <div className="sim-field-foot">额外任务只算到这个方向上，不会平摊到五维</div>
          </div>

          <div className="sim-field">
            <div className="sim-field-head">
              <span>时间跨度</span>
              <b>{horizon} 天</b>
            </div>
            <div className="sim-domains">
              {HORIZONS.map((h) => (
                <button
                  key={h}
                  className={`sim-domain ${horizon === h ? 'on' : ''}`}
                  onClick={() => setHorizon(h)}
                >
                  {h} 天
                </button>
              ))}
            </div>
          </div>
        </div>

        <div className="sim-output">
          {busy && !result && <div className="skeleton" style={{ height: 220 }} />}

          {result && (
            <>
              <div className="grid grid-3" style={{ gap: 12 }}>
                <div className="card sim-kpi">
                  <div className="sim-kpi-label">累计 XP</div>
                  <div className="sim-kpi-value">{result.scenario.projected.xp}</div>
                  <div className="sim-kpi-foot">
                    不改 {result.baseline.projected.xp}
                    <span className={delta && delta.xp > 0 ? 'up' : ''}>
                      {delta && delta.xp > 0 ? ` +${delta.xp}` : ' ±0'}
                    </span>
                  </div>
                </div>
                <div className="card sim-kpi">
                  <div className="sim-kpi-label">等级</div>
                  <div className="sim-kpi-value">
                    Lv.{result.scenario.projected.level}
                    <small>{result.scenario.projected.level_name}</small>
                  </div>
                  <div className="sim-kpi-foot">
                    不改 Lv.{result.baseline.projected.level}
                    {delta && delta.level > 0 && <span className="up"> +{delta.level}</span>}
                  </div>
                </div>
                <div className="card sim-kpi">
                  <div className="sim-kpi-label">完成任务</div>
                  <div className="sim-kpi-value">
                    {Math.round(result.scenario.projected.tasks)}
                    <small>个</small>
                  </div>
                  <div className="sim-kpi-foot">
                    不改 {Math.round(result.baseline.projected.tasks)}
                    {delta && delta.tasks > 0 && <span className="up"> +{Math.round(delta.tasks)}</span>}
                  </div>
                </div>
              </div>

              <div className="card mt-16">
                <div className="card-head">
                  <div>
                    <div className="card-title">五维雷达对比</div>
                    <div className="card-desc">
                      只有「{DOMAINS[result.assumptions.focus_domain]?.label}」这一维吃额外投入，
                      其余保持不变——这才是诚实的算法
                    </div>
                  </div>
                </div>
                <div className="sim-radar">
                  {radar.map((r) => (
                    <div key={r.domain} className="sim-radar-row">
                      <span className="sim-radar-label">{r.label}</span>
                      <div className="sim-radar-track">
                        <i style={{ width: `${r.from}%` }} />
                        {r.delta > 0 && (
                          // 增量段宽度必须等于 to - from。之前按 maxDelta 归一化，
                          // 结果 92 分画成了 100%——图形比数字更容易被信，不能糊弄。
                          <b style={{ left: `${r.from}%`, width: `${Math.min(100 - r.from, r.to - r.from)}%` }} />
                        )}
                      </div>
                      <span className="sim-radar-num">
                        {r.from}
                        {r.delta !== 0 && (
                          <em className={r.delta > 0 ? 'up' : 'down'}>
                            {' '}
                            → {r.to} ({r.delta > 0 ? '+' : ''}
                            {r.delta})
                          </em>
                        )}
                      </span>
                    </div>
                  ))}
                </div>
              </div>

              <div className="card mt-16">
                <div className="card-head">
                  <div>
                    <div className="card-title">目标达成概率</div>
                    <div className="card-desc">
                      用「需要的日均进度」和「实际的日均进度」比，再过一层 logistic
                    </div>
                  </div>
                </div>
                {result.goals.length === 0 && <div className="small muted">还没有活跃目标。</div>}
                <div className="sim-goals">
                  {result.goals.map((g) => (
                    <div key={g.id} className="sim-goal">
                      <div className="sim-goal-title">
                        <span>{g.title}</span>
                        <span className="small muted">
                          {g.days_left == null ? '无期限' : `剩 ${g.days_left} 天`}
                        </span>
                      </div>
                      <div className="bar sm">
                        <i style={{ width: `${g.progress}%` }} />
                      </div>
                      <div className="sim-goal-foot">
                        <span>进度 {g.progress}%</span>
                        <span>
                          概率{' '}
                          <b className={probClass(g.prob_now)}>{pct(g.prob_now)}</b>
                          {g.prob_after != null && g.prob_now != null && g.prob_after !== g.prob_now && (
                            <>
                              {' '}
                              → <b className={probClass(g.prob_after)}>{pct(g.prob_after)}</b>
                            </>
                          )}
                        </span>
                        <span className="small muted">{g.note}</span>
                      </div>
                    </div>
                  ))}
                </div>
              </div>

              <div className="sim-caveat">{result.caveat}</div>
            </>
          )}
        </div>
        </div>
      )}
    </div>
  )
}
