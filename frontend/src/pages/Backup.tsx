import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import type { BackupSummary } from '../types'
import { useToast } from '../components/Toast'

const TABLE_LABELS: Record<string, string> = {
  users: '用户',
  agents: 'Agent 配置',
  goals: '目标',
  tasks: '任务',
  habits: '习惯',
  habit_logs: '习惯打卡',
  journals: '日志',
  agent_runs: 'Agent 执行记录',
  memories: '长期记忆',
  insights: '洞察与周报',
  events: '事件流',
  conversations: '会话',
  messages: '消息',
  notifications: '通知',
  debates: '圆桌讨论',
}

const TABLE_COLORS: Record<string, string> = {
  tasks: '#7c5cff',
  habit_logs: '#34d399',
  agent_runs: '#22d3ee',
  memories: '#f472b6',
  events: '#fbbf24',
  messages: '#a78bfa',
  notifications: '#fb923c',
  debates: '#38bdf8',
}

export default function Backup({ refresh }: { refresh: () => void }) {
  const [sum, setSum] = useState<BackupSummary | null>(null)
  const [loading, setLoading] = useState(true)
  const toast = useToast()

  const load = useCallback(async () => {
    try {
      setSum(await api.backupSummary())
    } catch (e: any) {
      toast(e.message || '备份概况加载失败', 'err')
    } finally {
      setLoading(false)
    }
  }, [toast])

  useEffect(() => {
    load()
  }, [load])

  const [exporting, setExporting] = useState<'json' | 'markdown' | null>(null)

  const download = async (fmt: 'json' | 'markdown') => {
    setExporting(fmt)
    try {
      // 带令牌取回 blob 再下载：`<a href>` 的导航请求不带 Authorization，
      // 开了强制鉴权后点了会静默失败
      await api.backupDownload(fmt)
      toast(fmt === 'json' ? '已导出完整 JSON 备份' : '已导出 Markdown 归档', 'ok')
    } catch (e: any) {
      toast(e.message || '导出失败', 'err')
    } finally {
      setExporting(null)
    }
  }

  if (loading) {
    return (
      <div className="grid grid-2">
        <div className="skeleton" style={{ height: 190 }} />
        <div className="skeleton" style={{ height: 190 }} />
      </div>
    )
  }

  const counts = sum?.counts || {}
  const max = Math.max(1, ...Object.values(counts))

  return (
    <>
      <div className="card mb-16">
        <div className="card-head">
          <div>
            <div className="card-title">数据可携带</div>
            <div className="card-desc">
              你产生的每一条记录都属于你。这里可以随时把整个系统带走，不依赖任何平台。
            </div>
          </div>
          <button className="btn btn-ghost btn-xs" onClick={() => { load(); refresh() }}>
            刷新
          </button>
        </div>
        <div className="grid grid-4 mt-16">
          <div className="mini-stat">
            <div className="mini-k">总记录</div>
            <div className="mini-v">{sum?.total_rows ?? 0}</div>
          </div>
          <div className="mini-stat">
            <div className="mini-k">数据表</div>
            <div className="mini-v">{Object.keys(counts).length}</div>
          </div>
          <div className="mini-stat">
            <div className="mini-k">最早记录</div>
            <div className="mini-v sm">{sum?.since?.slice(0, 10) || '—'}</div>
          </div>
          <div className="mini-stat">
            <div className="mini-k">最近活动</div>
            <div className="mini-v sm">{sum?.last_activity?.slice(0, 16) || '—'}</div>
          </div>
        </div>
      </div>

      <div className="grid grid-2 mb-16">
        <div className="card export-card">
          <div className="export-ico" style={{ background: 'rgba(124,92,255,0.14)', color: '#c4b5fd' }}>
            {'{ }'}
          </div>
          <div className="export-title">完整 JSON 备份</div>
          <div className="export-desc">
            15 张表的全部字段，含 schema 版本号，可用于完整还原或迁移到自建实例。
          </div>
          <div className="export-meta">适合：换机、迁移、二次开发</div>
          <button className="btn" onClick={() => download('json')} disabled={exporting !== null}>
            {exporting === 'json' ? '导出中…' : '下载 JSON'}
          </button>
        </div>

        <div className="card export-card">
          <div className="export-ico" style={{ background: 'rgba(52,211,153,0.14)', color: '#a7f3d0' }}>
            #
          </div>
          <div className="export-title">人可读 Markdown 归档</div>
          <div className="export-desc">
            目标、任务、打卡、日志、洞察、圆桌讨论按章节整理，直接用编辑器打开就能读。
          </div>
          <div className="export-meta">适合：长期保存、年度回顾、打印</div>
          <button className="btn" onClick={() => download('markdown')} disabled={exporting !== null}>
            {exporting === 'markdown' ? '导出中…' : '下载 Markdown'}
          </button>
        </div>
      </div>

      <div className="card">
        <div className="card-head">
          <div>
            <div className="card-title">数据构成</div>
            <div className="card-desc">按记录数排序，帮助你了解系统的重心在哪里</div>
          </div>
        </div>
        <div className="dist mt-16">
          {Object.entries(counts)
            .sort((a, b) => b[1] - a[1])
            .map(([k, v]) => (
              <div className="dist-row" key={k}>
                <div className="dist-name">{TABLE_LABELS[k] || k}</div>
                <div className="dist-bar">
                  <i
                    style={{
                      width: `${Math.max(2, (v / max) * 100)}%`,
                      background: TABLE_COLORS[k] || '#6b7085',
                    }}
                  />
                </div>
                <div className="dist-num">{v}</div>
              </div>
            ))}
        </div>
        <div className="small muted mt-16">
          完整还原：JSON 备份按外键顺序排列，重新导入即可恢复全部关系数据。Markdown 归档不含结构化 ID，
          仅用于阅读与长期保存。
        </div>
      </div>
    </>
  )
}
