import { useState } from 'react'
import type { Citation } from '../types'

/**
 * 回答的依据列表。
 *
 * 两种状态必须区分开，否则等于替模型伪造引用：
 * - cited=true：模型在正文里标了 [n]，点开就是它引用的原文
 * - cited=false：检索到了但正文没提，只能算「可能相关」
 */
export default function CitationList({ items }: { items: Citation[] }) {
  const [open, setOpen] = useState(false)
  if (!items.length) return null

  const cited = items.filter((c) => c.cited)
  const uncited = items.filter((c) => !c.cited)
  const head = cited.length
    ? `引用了 ${cited.length} 条记录`
    : `检索到 ${uncited.length} 条相关记录（未在正文中引用）`

  return (
    <div className="cite-wrap">
      <button className="cite-toggle" onClick={() => setOpen((v) => !v)}>
        <span className="cite-dot" />
        {head}
        <span className="cite-caret">{open ? '收起' : '展开'}</span>
      </button>

      {open && (
        <div className="cite-list">
          {items.map((c) => (
            <div key={`${c.kind}-${c.id}-${c.ref}`} className={`cite-item ${c.cited ? '' : 'uncited'}`}>
              <div className="cite-head">
                <span className="cite-ref">[{c.ref}]</span>
                <span className={`cite-kind k-${c.kind}`}>{c.kind_label}</span>
                <span className="cite-title">{c.title}</span>
                {c.link && (
                  <a className="cite-link" href={c.link}>
                    查看原文
                  </a>
                )}
              </div>
              <div className="cite-snippet">{c.snippet}</div>
              {!c.cited && <div className="cite-note">正文没有引用这条，仅供参考</div>}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
