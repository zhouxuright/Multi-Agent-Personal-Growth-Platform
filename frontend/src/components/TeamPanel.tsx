import { useState } from 'react'
import { api } from '../api'
import type { TeamSolve } from '../types'
import { AGENT_META } from '../types'
import Markdown from './Markdown'
import { useToast } from './Toast'

const EXAMPLES = [
  '我最近总是熬夜，钱也花得凶，学习落下了，该怎么办',
  '这周要不要报那个课？时间和钱都紧张',
  '如何在两周内把接口联调收尾，同时不搞垮身体',
]

const ALL_CODES = ['planner', 'coach', 'guardian', 'banker', 'reviewer']

export default function TeamPanel({ onActivity }: { onActivity?: () => void }) {
  const toast = useToast()
  const [text, setText] = useState('')
  const [picked, setPicked] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<TeamSolve | null>(null)
  const [openMember, setOpenMember] = useState<string | null>(null)

  function toggle(code: string) {
    if (picked.includes(code)) {
      setPicked(picked.filter((c) => c !== code))
      return
    }
    if (picked.length >= 3) {
      // 之前是静默 slice(-3)，用户选第 4 个时第 1 个会悄悄消失，很容易选错人
      toast(`最多同时 3 位，已替换掉最早选的 ${AGENT_META[picked[0]]?.name || picked[0]}`, 'info')
      setPicked([...picked.slice(1), code])
      return
    }
    setPicked([...picked, code])
  }

  async function solve() {
    const q = text.trim()
    if (q.length < 4) {
      toast('把问题说完整一点，至少一句话', 'err')
      return
    }
    setBusy(true)
    try {
      const res = await api.teamSolve(q, picked)
      setResult(res)
      setOpenMember(res.members[0]?.code || null)
      onActivity?.()
    } catch (e: any) {
      toast(e.message || '会诊失败', 'err')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="card mt-16">
      <div className="card-head">
        <div>
          <div className="card-title">团队会诊 · 一个问题，几个视角</div>
          <div className="card-desc">
            把你的难题同时交给 2-3 位 Agent，各自只从自己的领域给判断，再由主责 Agent 合成一份能照做的方案
          </div>
        </div>
        {result && <span className="tag tag-soft">{result.members.length} 位参与</span>}
      </div>

      <div className="team-input mt-16">
        <textarea
          rows={2}
          value={text}
          maxLength={500}
          placeholder="例如：我最近总是熬夜，钱也花得凶，学习落下了，该怎么办"
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) solve()
          }}
        />
        <div className="team-picker">
          <span className="tiny dim">指定成员（不选就自动配）</span>
          <div className="team-chips">
            {ALL_CODES.map((code) => {
              const meta = AGENT_META[code]
              const on = picked.includes(code)
              return (
                <button
                  key={code}
                  className={`team-chip ${on ? 'on' : ''}`}
                  style={on ? { borderColor: `${meta.color}66`, color: meta.color } : undefined}
                  onClick={() => toggle(code)}
                >
                  {meta.emoji} {meta.name}
                </button>
              )
            })}
          </div>
          <button className="btn btn-primary btn-sm" onClick={solve} disabled={busy}>
            {busy ? <span className="spin" /> : '开始会诊'}
          </button>
        </div>
        {!result && (
          <div className="chips mt-12">
            {EXAMPLES.map((x) => (
              <button key={x} className="chip" onClick={() => setText(x)}>
                {x}
              </button>
            ))}
          </div>
        )}
      </div>

      {result && (
        <div className="team-result">
          <div className="team-why">
            <span className="tag tag-soft">
              {AGENT_META[result.primary]?.name || result.primary} 牵头
            </span>
            <span className="tiny dim">{result.reason}</span>
          </div>

          <div className="team-members">
            {result.members.map((m) => {
              const open = openMember === m.code
              return (
                <div
                  key={m.code}
                  className={`team-member ${open ? 'open' : ''}`}
                  style={{ ['--agent-glow' as string]: `${m.color}22` }}
                  onClick={() => setOpenMember(open ? null : m.code)}
                >
                  <div className="team-member-head">
                    <span className="team-ava" style={{ background: `${m.color}22`, color: m.color }}>
                      {m.emoji}
                    </span>
                    <div className="team-member-main">
                      <div className="team-member-name">
                        {m.name}
                        <span className="team-angle">{m.angle}</span>
                      </div>
                      <div className="tiny dim">
                        {m.engine === 'llm' ? 'LLM' : '规则'} · {m.latency_ms} ms
                      </div>
                    </div>
                    <span className="tiny dim">{open ? '收起' : '展开'}</span>
                  </div>
                  <div className={`team-reply ${open ? '' : 'clamp'}`}>
                    <Markdown text={m.reply} />
                  </div>
                </div>
              )
            })}
          </div>

          <div className="team-synth">
            <div className="team-synth-head">
              <span className="team-synth-ico">◆</span>
              合成方案
              <span className="tiny dim">由 {AGENT_META[result.primary]?.name || result.primary} 汇总</span>
            </div>
            <Markdown text={result.synthesis} />
          </div>
        </div>
      )}
    </div>
  )
}
