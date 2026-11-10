import { useEffect, useState } from 'react'
import { api } from '../api'
import type { Memory, MemoryChain } from '../types'

const SLOT_LABEL: Record<string, string> = {
  residence: '居住地',
  wake: '起床时间',
  sleep: '睡觉时间',
  job: '职业',
}

/**
 * 口径变更：被新事实取代的旧记忆。
 *
 * 这张表存在的意义不是「展示历史」，而是让用户能核对一件事：
 * **它现在记住的版本，是不是我最后说的那个版本**。
 * 所以每一条都能点开看完整链条，而不是只给一个「已更新」。
 */
export default function MemoryChains() {
  const [items, setItems] = useState<Memory[]>([])
  const [openId, setOpenId] = useState<number | null>(null)
  const [chain, setChain] = useState<MemoryChain | null>(null)

  useEffect(() => {
    api
      .supersededMemories(20)
      .then(setItems)
      .catch(() => {})
  }, [])

  async function toggle(id: number) {
    if (openId === id) {
      setOpenId(null)
      setChain(null)
      return
    }
    setOpenId(id)
    try {
      setChain(await api.memoryChain(id))
    } catch {
      setChain(null)
    }
  }

  if (items.length === 0) return null

  return (
    <div className="mc-wrap">
      <div className="mc-head">
        <b>口径变更 {items.length}</b>
        <span className="tiny dim">同一个属性被新说法覆盖，旧值留档可查</span>
      </div>
      {items.map((m) => (
        <div key={m.id} className="mc-item">
          <button className="mc-row" onClick={() => toggle(m.id)}>
            <span className="mc-slot">{SLOT_LABEL[m.slot] || m.slot || '记忆'}</span>
            <span className="mc-old">{m.content}</span>
            <span className="mc-arrow">→ 已更新</span>
          </button>
          {openId === m.id && chain && (
            <div className="mc-chain">
              {chain.values.map((v, i) => {
                const isActive = v.status === 'active'
                // 后继记录被删掉时，链尾可能一个 active 都没有，
                // 这时把最后一节标成「最新一条」，而不是让用户看到全是被取代
                const isLast = i === chain.values.length - 1
                const noActive = !chain.values.some((x) => x.status === 'active')
                return (
                  <div key={v.id} className={`mc-node ${isActive || (noActive && isLast) ? 'on' : ''}`}>
                    <span className="mc-node-idx">{i + 1}</span>
                    <span className="mc-node-text">{v.content}</span>
                    <span className="mc-node-meta">
                      {isActive
                        ? '当前生效'
                        : noActive && isLast
                          ? '最新一条'
                          : `${v.superseded_at?.slice(0, 10) || ''} 被取代`}
                    </span>
                  </div>
                )
              })}
            </div>
          )}
        </div>
      ))}
    </div>
  )
}
