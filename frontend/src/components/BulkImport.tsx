import { useState } from 'react'
import { api } from '../api'
import type { BulkItem } from '../types'
import { DOMAINS, PRIORITY_LABEL } from '../types'
import { useToast } from './Toast'
import { Modal } from './ui'

const SAMPLE = `- 写完产品需求文档 #工作 P1 明天
- 跑步 5 公里 #健康 周六
* 读《深度工作》第三章 #学习 3天后
1. 整理本周消费账单 #理财 周五
- 和团队对齐下季度目标 #工作 下周`

type Row = BulkItem & { checked: boolean }

export default function BulkImport({ open, onClose, onDone }: { open: boolean; onClose: () => void; onDone: () => void }) {
  const toast = useToast()
  const [text, setText] = useState('')
  const [rows, setRows] = useState<Row[]>([])
  const [parsing, setParsing] = useState(false)
  const [importing, setImporting] = useState(false)

  function reset() {
    setText('')
    setRows([])
  }

  async function parse() {
    if (!text.trim()) {
      toast('先贴点东西进来', 'err')
      return
    }
    setParsing(true)
    try {
      const res = await api.bulkParse(text)
      if (!res.total) {
        toast('没解析出任务，检查一下是不是空行或纯符号', 'err')
        setRows([])
        return
      }
      // 默认勾上没重复的；重复的留给用户自己决定
      setRows(res.items.map((i) => ({ ...i, checked: !i.dup_of && !i.dup_line })))
      toast(`解析出 ${res.total} 条${res.duplicates ? `，${res.duplicates} 条可能重复` : ''}`, 'ok')
    } catch (e: any) {
      toast(e.message || '解析失败', 'err')
    } finally {
      setParsing(false)
    }
  }

  function patch(idx: number, patch: Partial<Row>) {
    setRows((prev) => prev.map((r, i) => (i === idx ? { ...r, ...patch } : r)))
  }

  async function submit() {
    const picked = rows.filter((r) => r.checked && r.title.trim())
    if (!picked.length) {
      toast('一条都没勾，先选要导入的', 'err')
      return
    }
    setImporting(true)
    try {
      const res = await api.bulkCreate(
        picked.map((r) => ({
          title: r.title.trim(),
          domain: r.domain,
          priority: r.priority,
          due_date: r.due_date,
          xp_reward: r.xp_reward,
        })),
        true,
      )
      toast(`建了 ${res.created} 条${res.skipped ? `，跳过 ${res.skipped} 条重复` : ''}`, 'ok')
      reset()
      onDone()
      onClose()
    } catch (e: any) {
      toast(e.message || '导入失败', 'err')
    } finally {
      setImporting(false)
    }
  }

  const checked = rows.filter((r) => r.checked).length
  const dup = rows.filter((r) => r.dup_of || r.dup_line).length

  return (
    <Modal open={open} onClose={onClose} title="批量粘贴" wide>
      <div className="grid gap-12">
        <div className="tiny muted" style={{ lineHeight: 1.7 }}>
          一行一条。行首的 - * 1. 和复选框会被忽略，<code>#领域</code> 指定分类，
          <code>P1</code> 指定优先级，「明天 / 周五 / 3天后 / 11月20日」会自动算成日期。
          解析只是预览，勾选之后才真正建任务。
        </div>

        <textarea
          rows={7}
          placeholder={SAMPLE}
          value={text}
          onChange={(e) => setText(e.target.value)}
          style={{ fontFamily: 'inherit', lineHeight: 1.7 }}
        />

        <div className="flex gap-8 items-center">
          <button className="btn btn-primary" onClick={parse} disabled={parsing}>
            {parsing ? '解析中…' : '解析'}
          </button>
          <button className="btn btn-ghost" onClick={() => setText(SAMPLE)}>
            填入示例
          </button>
          {rows.length > 0 && (
            <span className="tiny dim">
              解析出 {rows.length} 条{dup ? ` · ${dup} 条可能重复` : ''}
            </span>
          )}
        </div>

        {rows.length > 0 && (
          <div className="bi-list">
            {rows.map((r, idx) => (
              <div key={`${r.line_no}-${idx}`} className={`bi-row ${r.checked ? '' : 'off'}`}>
                <button
                  className={`check ${r.checked ? 'on' : ''}`}
                  onClick={() => patch(idx, { checked: !r.checked })}
                  title={r.checked ? '不导入' : '导入'}
                >
                  {r.checked ? '✓' : ''}
                </button>
                <div className="bi-main">
                  <input
                    className="bi-title"
                    value={r.title}
                    onChange={(e) => patch(idx, { title: e.target.value })}
                  />
                  <div className="bi-meta tiny dim">
                    <span>第 {r.line_no} 行</span>
                    {r.dup_of && <span className="bi-dup">和已有任务重复</span>}
                    {r.dup_line && <span className="bi-dup">和第 {r.dup_line} 行重复</span>}
                    {!r.dup_of && !r.dup_line && r.confidence < 0.5 && (
                      <span className="bi-low">没识别出日期和优先级</span>
                    )}
                  </div>
                </div>
                <select
                  className="bi-sel"
                  value={r.domain}
                  onChange={(e) => patch(idx, { domain: e.target.value })}
                >
                  {Object.entries(DOMAINS).map(([k, v]) => (
                    <option key={k} value={k}>
                      {v.label}
                    </option>
                  ))}
                </select>
                <select
                  className="bi-sel bi-sel-sm"
                  value={r.priority}
                  onChange={(e) => patch(idx, { priority: Number(e.target.value) })}
                >
                  {[1, 2, 3, 4].map((p) => (
                    <option key={p} value={p}>
                      {PRIORITY_LABEL[p]}
                    </option>
                  ))}
                </select>
                <input
                  type="date"
                  className="bi-date"
                  value={r.due_date || ''}
                  onChange={(e) => patch(idx, { due_date: e.target.value || null })}
                />
              </div>
            ))}
          </div>
        )}

        {rows.length > 0 && (
          <div className="flex gap-8 items-center">
            <button className="btn btn-primary" onClick={submit} disabled={importing || !checked}>
              {importing ? '导入中…' : `导入 ${checked} 条`}
            </button>
            <button className="btn btn-ghost" onClick={() => setRows([])}>
              重新贴
            </button>
            <span className="tiny dim">重复的默认不勾，要建就自己勾上</span>
          </div>
        )}
      </div>
    </Modal>
  )
}
