import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import type { MetricMeta, Trigger, TriggerCondition, TriggerEval } from '../types'
import { AGENT_META } from '../types'
import { fmtTime } from '../utils'
import { useToast } from './Toast'

const OP_LABEL: Record<string, string> = {
  '>=': '大于等于',
  '<=': '小于等于',
  '==': '等于',
  '>': '大于',
  '<': '小于',
}

type FormState = {
  name: string
  logic: 'and' | 'or'
  conditions: TriggerCondition[]
  agent_code: string
  cooldown_hours: number
  hint: string
}

const DEFAULT_COND: TriggerCondition = {
  metric: 'habit_gap',
  op: '>=',
  threshold: 3,
  window_days: 7,
  target: '',
}

const EMPTY: FormState = {
  name: '',
  logic: 'and',
  conditions: [{ ...DEFAULT_COND }],
  agent_code: 'guardian',
  cooldown_hours: 24,
  hint: '',
}

export default function TriggerPanel({ onActivity }: { onActivity?: () => void }) {
  const toast = useToast()
  const [items, setItems] = useState<Trigger[]>([])
  const [metrics, setMetrics] = useState<MetricMeta[]>([])
  const [evals, setEvals] = useState<Record<number, TriggerEval>>({})
  const [busy, setBusy] = useState<number | null>(null)
  const [running, setRunning] = useState(false)
  const [formOpen, setFormOpen] = useState(false)
  const [form, setForm] = useState<FormState>(EMPTY)
  const [saving, setSaving] = useState(false)

  const load = useCallback(() => {
    api.triggers().then(setItems).catch(() => setItems([]))
  }, [])

  useEffect(() => {
    load()
    api.triggerMetrics().then(setMetrics).catch(() => setMetrics([]))
  }, [load])

  const metaOf = (key: string) => metrics.find((m) => m.key === key)

  function patchCond(idx: number, patch: Partial<TriggerCondition>) {
    setForm((f) => ({
      ...f,
      conditions: f.conditions.map((c, i) => (i === idx ? { ...c, ...patch } : c)),
    }))
  }

  function pickMetric(idx: number, key: string) {
    const m = metaOf(key)
    // 换指标时把比较符和阈值一起换成该指标的默认值，
    // 否则会留下「完成率 >= 3%」这种一看就不对劲的组合
    patchCond(idx, {
      metric: key,
      op: m?.op || '>=',
      threshold: m?.threshold ?? 3,
      target: key === 'habit_gap' ? form.conditions[idx]?.target || '' : '',
    })
  }

  function addCond() {
    setForm((f) => ({ ...f, conditions: [...f.conditions, { ...DEFAULT_COND }] }))
  }

  function removeCond(idx: number) {
    setForm((f) => ({
      ...f,
      conditions: f.conditions.length > 1 ? f.conditions.filter((_, i) => i !== idx) : f.conditions,
    }))
  }

  async function test(rule: Trigger) {
    setBusy(rule.id)
    try {
      const res = await api.testTrigger(rule.id)
      setEvals((prev) => ({ ...prev, [rule.id]: res }))
    } catch (e: any) {
      toast(e.message || '试运行失败', 'err')
    } finally {
      setBusy(null)
    }
  }

  async function toggle(rule: Trigger) {
    try {
      await api.updateTrigger(rule.id, { enabled: !rule.enabled })
      load()
    } catch (e: any) {
      toast(e.message || '更新失败', 'err')
    }
  }

  async function remove(rule: Trigger) {
    try {
      await api.deleteTrigger(rule.id)
      toast('规则已删除', 'ok')
      load()
    } catch (e: any) {
      toast(e.message || '删除失败', 'err')
    }
  }

  async function runAll() {
    setRunning(true)
    try {
      const res = await api.runTriggers(true)
      toast(res.count ? `触发了 ${res.count} 条，结果已进通知中心` : '没有规则满足条件，什么都没推', res.count ? 'ok' : 'err')
      load()
      onActivity?.()
    } catch (e: any) {
      toast(e.message || '执行失败', 'err')
    } finally {
      setRunning(false)
    }
  }

  async function save() {
    const conds = form.conditions
    if (!conds.length || !conds[0].metric) {
      toast('先选一个指标', 'err')
      return
    }
    setSaving(true)
    try {
      // 单条件仍然提交扁平字段：数据库里一行三个字段比一个只有元素的数组好读，
      // 用户以后把它改成组合条件时后端会自动把扁平字段同步成第一条。
      const body: Partial<Trigger> =
        conds.length === 1
          ? {
              name: form.name.trim(),
              metric: conds[0].metric,
              op: conds[0].op,
              threshold: Number(conds[0].threshold),
              window_days: Number(conds[0].window_days),
              target: conds[0].target.trim(),
              agent_code: form.agent_code,
              cooldown_hours: Number(form.cooldown_hours),
              hint: form.hint.trim(),
            }
          : {
              name: form.name.trim(),
              metric: conds[0].metric,
              conditions: conds.map((c) => ({ ...c, threshold: Number(c.threshold), window_days: Number(c.window_days) })),
              logic: form.logic,
              agent_code: form.agent_code,
              cooldown_hours: Number(form.cooldown_hours),
              hint: form.hint.trim(),
            }
      const rule = await api.createTrigger(body)
      toast(`已创建 · ${rule.condition_label}`, 'ok')
      setForm(EMPTY)
      setFormOpen(false)
      load()
    } catch (e: any) {
      toast(e.message || '创建失败', 'err')
    } finally {
      setSaving(false)
    }
  }

  const enabled = items.filter((r) => r.enabled).length
  const cooling = items.filter((r) => r.cooling_hours > 0).length
  const multi = form.conditions.length > 1

  return (
    <div className="card mt-16">
      <div className="card-head">
        <div>
          <div className="card-title">什么情况下主动来找你</div>
          <div className="card-desc">
            上面那套是「到点就说话」，说不出「你已经连续 4 天没运动」。这里换成指标触发：
            指标过线才开口，没过线就一直闭嘴，每条规则还有冷却期，不会天天轰炸。
            一条规则可以挂多个条件，用「且」或「或」连起来——单看「运动断了」不值得插话，
            「运动断了且这周任务只完成一半」才是真的在滑坡。
          </div>
        </div>
        <span className="tag tag-soft">
          {items.length ? `${enabled}/${items.length} 条在监控${cooling ? ` · ${cooling} 条冷却中` : ''}` : '还没有规则'}
        </span>
      </div>

      <div className="trg-toolbar mt-16">
        <button className="btn btn-primary btn-sm" onClick={() => setFormOpen((v) => !v)}>
          {formOpen ? '收起' : '新建规则'}
        </button>
        <button className="btn btn-ghost btn-sm" onClick={runAll} disabled={running}>
          {running ? '检查中…' : '立即检查一遍'}
        </button>
        <span className="tiny dim">
          冷却中的规则不会被「立即检查」跳过，但同一类型通知当天只留一条
        </span>
      </div>

      {formOpen && (
        <div className="trg-form mt-12">
          <div className="trg-cond-head">
            <span className="tiny dim">
              {multi ? `共 ${form.conditions.length} 条条件，全部满足才触发` : '监控条件'}
            </span>
            {multi && (
              <div className="trg-logic">
                <button
                  className={`trg-logic-btn ${form.logic === 'and' ? 'on' : ''}`}
                  onClick={() => setForm({ ...form, logic: 'and' })}
                >
                  且（全部满足）
                </button>
                <button
                  className={`trg-logic-btn ${form.logic === 'or' ? 'on' : ''}`}
                  onClick={() => setForm({ ...form, logic: 'or' })}
                >
                  或（任一满足）
                </button>
              </div>
            )}
          </div>

          <div className="trg-cond-list mt-8">
            {form.conditions.map((cond, idx) => {
              const m = metaOf(cond.metric)
              return (
                <div className="trg-cond-row" key={idx}>
                  <div className="trg-cond-idx">{idx + 1}</div>
                  <label className="trg-field">
                    <span className="tiny dim">监控什么</span>
                    <select value={cond.metric} onChange={(e) => pickMetric(idx, e.target.value)}>
                      {metrics.map((mm) => (
                        <option key={mm.key} value={mm.key}>
                          {mm.label}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="trg-field trg-narrow">
                    <span className="tiny dim">条件</span>
                    <select value={cond.op} onChange={(e) => patchCond(idx, { op: e.target.value })}>
                      {Object.entries(OP_LABEL).map(([k, v]) => (
                        <option key={k} value={k}>
                          {v}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="trg-field trg-narrow">
                    <span className="tiny dim">阈值{m ? `（${m.unit || '值'}）` : ''}</span>
                    <input
                      type="number"
                      value={cond.threshold}
                      onChange={(e) => patchCond(idx, { threshold: Number(e.target.value) })}
                    />
                  </label>
                  <label className="trg-field trg-narrow">
                    <span className="tiny dim">窗口（天）</span>
                    <input
                      type="number"
                      min={1}
                      max={90}
                      value={cond.window_days}
                      onChange={(e) => patchCond(idx, { window_days: Number(e.target.value) })}
                    />
                  </label>
                  {form.conditions.length > 1 && (
                    <button className="trg-cond-del" onClick={() => removeCond(idx)} title="删掉这条条件">
                      ×
                    </button>
                  )}
                  {cond.metric === 'habit_gap' && (
                    <label className="trg-field trg-cond-target">
                      <span className="tiny dim">限定习惯（留空看最差的那个）</span>
                      <input
                        value={cond.target}
                        placeholder="例如：运动"
                        onChange={(e) => patchCond(idx, { target: e.target.value })}
                      />
                    </label>
                  )}
                </div>
              )
            })}
          </div>

          <div className="trg-form-actions mt-8">
            <button className="btn btn-ghost btn-sm" onClick={addCond} disabled={form.conditions.length >= 4}>
              + 再加一条条件
            </button>
            <span className="tiny dim">
              {form.conditions.length >= 4 ? '最多 4 条，再多自己都说不清' : '多条件时「且」更严，「或」更吵，按需要选'}
            </span>
          </div>

          <div className="trg-row mt-8">
            <label className="trg-field">
              <span className="tiny dim">谁来提醒</span>
              <select
                value={form.agent_code}
                onChange={(e) => setForm({ ...form, agent_code: e.target.value })}
              >
                {Object.entries(AGENT_META).map(([code, m]) => (
                  <option key={code} value={code}>
                    {m.name} · {m.role}
                  </option>
                ))}
              </select>
            </label>
            <label className="trg-field trg-narrow">
              <span className="tiny dim">冷却（小时）</span>
              <input
                type="number"
                min={1}
                max={720}
                value={form.cooldown_hours}
                onChange={(e) => setForm({ ...form, cooldown_hours: Number(e.target.value) })}
              />
            </label>
            <label className="trg-field">
              <span className="tiny dim">规则名（留空用指标名）</span>
              <input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
            </label>
          </div>

          <div className="trg-row mt-8">
            <label className="trg-field">
              <span className="tiny dim">额外要求（会写进提示词，比如「先问是不是不舒服，别催」）</span>
              <input
                value={form.hint}
                maxLength={300}
                onChange={(e) => setForm({ ...form, hint: e.target.value })}
              />
            </label>
          </div>

          {!multi && metaOf(form.conditions[0].metric) && (
            <div className="trg-hint mt-8 tiny dim">{metaOf(form.conditions[0].metric)?.hint}</div>
          )}

          <div className="trg-form-actions mt-12">
            <button className="btn btn-primary btn-sm" onClick={save} disabled={saving}>
              {saving ? '保存中…' : '保存规则'}
            </button>
            <button className="btn btn-ghost btn-sm" onClick={() => setForm(EMPTY)}>
              重置
            </button>
          </div>
        </div>
      )}

      {items.length === 0 && (
        <div className="mem-empty mt-12">
          还没有条件规则。内置六条应该已经在了（连续 3 天没运动、逾期任务堆积、目标停滞一周、
          连续几天精力偏低、五天没写日记、运动断档且任务拖沓），如果这里空着说明被删光了，点「新建规则」加一条。
        </div>
      )}

      <div className="trg-list mt-16">
        {items.map((rule) => {
          const am = AGENT_META[rule.agent_code]
          const ev = evals[rule.id]
          return (
            <div key={rule.id} className={`trg-item ${rule.enabled ? '' : 'off'}`}>
              <div className="trg-main">
                <span
                  className="trg-ava"
                  style={{ background: `${am?.color || '#8b90a6'}22`, color: am?.color || '#8b90a6' }}
                >
                  {am?.emoji || '◆'}
                </span>
                <div className="trg-info">
                  <div className="trg-name">
                    {rule.name}
                    {rule.combo && <span className="tag tag-soft trg-badge trg-badge-combo">组合</span>}
                    {rule.builtin && <span className="tag tag-soft trg-badge">内置</span>}
                    {!rule.enabled && <span className="tag tag-soft trg-badge">已暂停</span>}
                    {rule.cooling_hours > 0 && (
                      <span className="tag tag-soft trg-badge trg-cooling">
                        冷却 {rule.cooling_hours}h
                      </span>
                    )}
                  </div>
                  <div className="trg-meta tiny dim">
                    <span className="trg-cond">{rule.condition_label}</span>
                    <span>·</span>
                    <span>{rule.agent_name}</span>
                    {rule.last_fired_at && (
                      <>
                        <span>·</span>
                        <span>上次 {fmtTime(rule.last_fired_at)}</span>
                      </>
                    )}
                    {rule.fire_count > 0 && (
                      <>
                        <span>·</span>
                        <span>触发过 {rule.fire_count} 次</span>
                      </>
                    )}
                  </div>
                </div>
              </div>

              <div className="trg-actions">
                <button
                  className={`switch ${rule.enabled ? 'on' : ''}`}
                  onClick={() => toggle(rule)}
                  title={rule.enabled ? '暂停' : '启用'}
                >
                  <i />
                </button>
                <button className="btn btn-ghost btn-xs" onClick={() => test(rule)} disabled={busy === rule.id}>
                  {busy === rule.id ? '算…' : '试一下'}
                </button>
                <button className="btn btn-ghost btn-xs trg-del" onClick={() => remove(rule)}>
                  删除
                </button>
              </div>

              {ev && (
                <div className={`trg-eval ${ev.hit ? 'hit' : ''}`}>
                  <div className="trg-eval-head">
                    {ev.combo ? (
                      <>
                        <span className="trg-eval-val">
                          {ev.value ?? 0}/{ev.parts.length}
                        </span>
                        <span className="tiny dim">
                          条命中 · {ev.logic === 'or' ? '任一满足即触发' : '全部满足才触发'}
                        </span>
                      </>
                    ) : (
                      <>
                        <span className="trg-eval-val">
                          {ev.value === null ? '—' : `${ev.value}${ev.unit}`}
                        </span>
                        <span className="tiny dim">
                          {ev.op} {ev.threshold}
                          {ev.unit}
                        </span>
                      </>
                    )}
                    <span className={`trg-verdict ${ev.hit ? 'hit' : ''}`}>
                      {!ev.comparable ? '数据不足' : ev.hit ? '会触发' : '不会触发'}
                    </span>
                  </div>

                  {ev.combo && ev.parts.length > 0 && (
                    <div className="trg-parts">
                      {ev.parts.map((p, i) => (
                        <div key={i} className={`trg-part ${p.hit ? 'hit' : ''}`}>
                          <i className="trg-part-dot" />
                          <span className="trg-part-label">{p.label}</span>
                          <span className="trg-part-val">
                            {p.value === null ? '—' : `${p.value}${p.unit}`}
                          </span>
                          <span className="trg-part-cond">
                            {p.op} {p.threshold}
                            {p.unit}
                          </span>
                          <span className={`trg-part-flag ${p.hit ? 'hit' : ''}`}>
                            {!p.comparable ? '数据不足' : p.hit ? '满足' : '不满足'}
                          </span>
                        </div>
                      ))}
                    </div>
                  )}

                  <div className="trg-eval-detail">{ev.detail}</div>
                  {ev.samples.length > 0 && (
                    <ul className="trg-samples">
                      {ev.samples.map((s, i) => (
                        <li key={i}>{s}</li>
                      ))}
                    </ul>
                  )}
                  {ev.advice && <div className="trg-advice tiny dim">建议动作：{ev.advice}</div>}
                </div>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}
