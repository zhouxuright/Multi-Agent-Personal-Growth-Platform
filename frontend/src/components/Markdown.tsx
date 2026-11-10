import React from 'react'

/** 轻量 Markdown 渲染：支持标题、粗体、行内代码、列表、引用、表格、分隔线。 */
function renderInline(text: string, keyPrefix: string): React.ReactNode[] {
  const nodes: React.ReactNode[] = []
  const regex = /(\*\*[^*]+\*\*|`[^`]+`)/g
  let last = 0
  let m: RegExpExecArray | null
  let i = 0
  while ((m = regex.exec(text)) !== null) {
    if (m.index > last) nodes.push(text.slice(last, m.index))
    const token = m[0]
    if (token.startsWith('**')) {
      nodes.push(<strong key={`${keyPrefix}-b${i++}`}>{token.slice(2, -2)}</strong>)
    } else {
      nodes.push(<code key={`${keyPrefix}-c${i++}`}>{token.slice(1, -1)}</code>)
    }
    last = m.index + token.length
  }
  if (last < text.length) nodes.push(text.slice(last))
  return nodes
}

export default function Markdown({ text }: { text: string }) {
  const lines = (text || '').split('\n')
  const blocks: React.ReactNode[] = []
  let i = 0
  let key = 0

  while (i < lines.length) {
    const line = lines[i]
    const trimmed = line.trim()

    if (!trimmed) {
      i++
      continue
    }

    // 表格
    if (trimmed.startsWith('|') && lines[i + 1]?.trim().match(/^\|[\s:-]+\|/)) {
      const header = trimmed.split('|').filter((c) => c.trim() !== '').map((c) => c.trim())
      i += 2
      const rows: string[][] = []
      while (i < lines.length && lines[i].trim().startsWith('|')) {
        rows.push(lines[i].split('|').filter((c) => c.trim() !== '').map((c) => c.trim()))
        i++
      }
      blocks.push(
        <table key={`t${key++}`}>
          <thead>
            <tr>{header.map((h, hi) => <th key={hi}>{renderInline(h, `th${hi}`)}</th>)}</tr>
          </thead>
          <tbody>
            {rows.map((r, ri) => (
              <tr key={ri}>{r.map((c, ci) => <td key={ci}>{renderInline(c, `td${ri}${ci}`)}</td>)}</tr>
            ))}
          </tbody>
        </table>
      )
      continue
    }

    // 标题
    const h = trimmed.match(/^(#{1,4})\s+(.*)$/)
    if (h) {
      const level = h[1].length
      const content = renderInline(h[2], `h${key}`)
      if (level <= 2) blocks.push(<h2 key={`h${key++}`}>{content}</h2>)
      else blocks.push(<h3 key={`h${key++}`}>{content}</h3>)
      i++
      continue
    }

    // 引用
    if (trimmed.startsWith('>')) {
      const quote: string[] = []
      while (i < lines.length && lines[i].trim().startsWith('>')) {
        quote.push(lines[i].trim().replace(/^>\s?/, ''))
        i++
      }
      blocks.push(<blockquote key={`q${key++}`}>{renderInline(quote.join(' '), `q${key}`)}</blockquote>)
      continue
    }

    // 分隔线
    if (/^(-{3,}|\*{3,})$/.test(trimmed)) {
      blocks.push(<hr key={`hr${key++}`} />)
      i++
      continue
    }

    // 有序列表
    if (/^\d+\.\s/.test(trimmed)) {
      const items: string[] = []
      while (i < lines.length && /^\d+\.\s/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^\d+\.\s/, ''))
        i++
      }
      blocks.push(
        <ol key={`ol${key++}`}>
          {items.map((it, ii) => <li key={ii}>{renderInline(it, `oli${ii}`)}</li>)}
        </ol>
      )
      continue
    }

    // 无序列表
    if (/^[-*]\s/.test(trimmed)) {
      const items: string[] = []
      while (i < lines.length && /^[-*]\s/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^[-*]\s/, ''))
        i++
      }
      blocks.push(
        <ul key={`ul${key++}`}>
          {items.map((it, ii) => <li key={ii}>{renderInline(it, `uli${ii}`)}</li>)}
        </ul>
      )
      continue
    }

    // 段落
    const para: string[] = []
    while (
      i < lines.length &&
      lines[i].trim() &&
      !lines[i].trim().startsWith('|') &&
      !lines[i].trim().match(/^(#{1,4})\s/) &&
      !lines[i].trim().startsWith('>') &&
      !/^\d+\.\s/.test(lines[i].trim()) &&
      !/^[-*]\s/.test(lines[i].trim())
    ) {
      para.push(lines[i].trim())
      i++
    }
    blocks.push(<p key={`p${key++}`}>{renderInline(para.join(' '), `p${key}`)}</p>)
  }

  return <div className="md">{blocks}</div>
}
