import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import type { AgentEvalCompare, AgentEvalRun, AgentEvalCase } from '../types'
import { useToast } from '../components/Toast'

const KIND_LABEL: Record<string, string> = {
  intent: '意图路由',
  parse: '任务解析',
  action: '工具选择',
}

const KIND_HINT: Record<string, string> = {
  intent: '这句话该交给哪个 Agent',
  parse: '能不能解析出结构化的任务',
  action: '该调哪个工具、动哪条数据',
}

function pct(v: number): string {
  return `${(v * 100).toFixed(1)}%`
}

function accClass(v: number): string {
  return v >= 0.95 ? 'good' : v >= 0.8 ? 'fair' : 'bad'
}

/** 一条用例：输入 → 期望 vs 实得。
 *
 * 失败的要能一眼看出差在哪，所以 `detail` 直接摊开，不折叠——
 * 折叠起来的话，用户点开十个才能找到真正坏的那条。 */
function CaseRow({ c }: { c: AgentEvalCase }) {
  return (
    <div className={`ev-case ${c.pass ? 'ok' : 'no'} ${c.strict ? '' : 'loose'}`}>
      <div className="ev-case-head">
        <span className={`ev-case-mark ${c.pass ? 'ok' : 'no'}`}>{c.pass ? '✓' : '✕'}</span>
        <span className="ev-case-input">{c.input}</span>
        <span className="ev-case-kind">{KIND_LABEL[c.kind] ?? c.kind}</span>
        {!c.strict && <span className="ev-case-loose">歧义 · 不计分</span>}
      </div>
      <div className="ev-case-body">
        <div className="ev-case-line">
          <span className="k">期望</span>
          <code>{JSON.stringify(c.expect)}</code>
        </div>
        <div className="ev-case-line">
          <span className="k">实得</span>
          <code>{JSON.stringify(c.got)}</code>
        </div>
        {c.note && <div className="ev-case-note">{c.note}</div>}
      </div>
    </div>
  )
}

export default function EvalLab() {
  const toast = useToast()
  const [cmp, setCmp] = useState<AgentEvalCompare | null>(null)
  const [shown, setShown] = useState<AgentEvalRun | null>(null)
  const [busy, setBusy] = useState(false)
  const [filter, setFilter] = useState<'all' | 'fail' | 'intent' | 'parse' | 'action'>('all')

  const load = useCallback(
    async (withLlm = false) => {
      setBusy(true)
      try {
        const got = await api.evalCompare(withLlm)
        setCmp(got)
        setShown(got.auto)
      } catch (e: any) {
        toast(e.message || '评测失败', 'err')
      } finally {
        setBusy(false)
      }
    },
    [toast],
  )

  useEffect(() => {
    // 默认不跑纯模型对比：那要全量调一遍模型，光打开页面就烧钱。
    // 想看真实差距，点「跑纯模型对比」。
    load(false)
  }, [load])

  const cases = (shown?.cases ?? []).filter((c) => {
    if (filter === 'all') return true
    if (filter === 'fail') return !c.pass
    return c.kind === filter
  })

  return (
    <div className="ev">
      <div className="ev-hero">
        <div>
          <div className="ev-hero-title">一句话进来，路由 / 解析 / 工具选择对不对</div>
          <div className="ev-hero-sub">
            26 条固定用例，覆盖三类行为。用例是代码里的常量、跑在固定夹具上，
            <b>不碰真实数据</b>——否则你删个任务评测就红了，那测的是「你有没有改数据」。
          </div>
        </div>
        <div className="ev-hero-actions">
          <button className="btn btn-ghost btn-xs" onClick={() => load(false)} disabled={busy}>
            {busy ? '跑…' : '重跑'}
          </button>
          <button className="btn btn-xs" onClick={() => load(true)} disabled={busy}>
            跑纯模型对比
          </button>
        </div>
      </div>

      {cmp && (
        <>
          <div className="ev-rows">
            {cmp.rows.map((r) => (
              <button
                key={r.engine}
                className={`card ev-row ${shown?.engine === r.engine ? 'on' : ''}`}
                onClick={() => {
                  if (r.engine === 'rule') setShown(cmp.rule)
                  else if (r.engine === 'auto') setShown(cmp.auto)
                  else if (cmp.llm) setShown(cmp.llm)
                }}
              >
                <div className="ev-row-label">{r.label}</div>
                <div className={`ev-row-acc ${accClass(r.accuracy)}`}>{pct(r.accuracy)}</div>
                <div className="ev-row-foot">
                  {r.passed}/{r.scored} 通过 · {r.llm_calls} 次模型调用
                </div>
              </button>
            ))}
          </div>

          <div className="ev-verdict">{cmp.verdict}</div>
        </>
      )}

      {shown && (
        <>
          <div className="card mt-16">
            <div className="card-head">
              <div>
                <div className="card-title">分类成绩</div>
                <div className="card-desc">
                  当前查看：{shown.engine === 'rule' ? '纯规则' : shown.engine === 'auto' ? '线上策略' : '纯模型'}
                  {' · '}
                  {shown.passed}/{shown.scored} 计分通过 · {shown.total - shown.scored} 条歧义仅记录 ·{' '}
                  {shown.elapsed_ms}ms
                  {shown.engine === 'llm' && ' · 工具选择类跳过（模型版会真的写库）'}
                </div>
              </div>
            </div>
            <div className="ev-kinds">
              {Object.entries(shown.by_kind).map(([kind, st]) => (
                <div key={kind} className="ev-kind">
                  <div className="ev-kind-head">
                    <span className="ev-kind-name">{KIND_LABEL[kind] ?? kind}</span>
                    <b className={accClass(st.accuracy)}>{pct(st.accuracy)}</b>
                  </div>
                  <div className="bar sm">
                    <i style={{ width: `${st.accuracy * 100}%` }} />
                  </div>
                  <div className="ev-kind-foot">
                    {st.passed}/{st.scored} 通过 · {KIND_HINT[kind] ?? ''}
                  </div>
                </div>
              ))}
            </div>
          </div>

          <div className="card mt-16">
            <div className="card-head">
              <div>
                <div className="card-title">逐条结果</div>
                <div className="card-desc">
                  失败的一眼能看出差在哪。标「歧义」的是人类也会分歧的样例，只记录不判分
                </div>
              </div>
              <div className="ev-filters">
                {(
                  [
                    ['all', '全部'],
                    ['fail', `失败 ${shown.failed}`],
                    ['intent', '意图'],
                    ['parse', '解析'],
                    ['action', '工具'],
                  ] as const
                ).map(([k, label]) => (
                  <button
                    key={k}
                    className={`ev-filter ${filter === k ? 'on' : ''}`}
                    onClick={() => setFilter(k)}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>
            <div className="ev-cases">
              {cases.length === 0 && <div className="small muted">没有符合条件的用例。</div>}
              {cases.map((c) => (
                <CaseRow key={c.id} c={c} />
              ))}
            </div>
          </div>

          <div className="sim-caveat">
            这是<b>回归基线</b>，不是能力上限。26 条用例能挡住「改了路由/解析逻辑后悄悄变差」，
            但挡不住没被写进用例的情况。加新功能后如果这个数字掉下来，就是回归。
          </div>
        </>
      )}
    </div>
  )
}
