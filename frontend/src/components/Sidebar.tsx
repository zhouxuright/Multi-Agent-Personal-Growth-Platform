import type { Overview, User } from '../types'

export type PageKey =
  | 'dashboard'
  | 'agents'
  | 'goals'
  | 'habits'
  | 'review'
  | 'interview'
  | 'simulate'
  | 'eval'
  | 'cost'
  | 'knowledge'
  | 'backup'

const NAV: { key: PageKey; icon: string; label: string }[] = [
  { key: 'dashboard', icon: '◈', label: '总览' },
  { key: 'agents', icon: '⬢', label: 'Agent 团队' },
  { key: 'goals', icon: '◎', label: '目标与任务' },
  { key: 'habits', icon: '◐', label: '习惯引擎' },
  { key: 'review', icon: '✧', label: '日志与复盘' },
  { key: 'interview', icon: '◔', label: '主动访谈' },
  { key: 'simulate', icon: '⌁', label: '沙盘推演' },
  { key: 'eval', icon: '⊞', label: '行为评测' },
  { key: 'cost', icon: '◍', label: '成本看板' },
  { key: 'knowledge', icon: '▤', label: '知识库' },
]

const SYSTEM: { key: PageKey; icon: string; label: string }[] = [
  { key: 'backup', icon: '⛁', label: '数据备份' },
]

export default function Sidebar({
  current,
  onChange,
  overview,
  account,
  onLogin,
  onLogout,
}: {
  current: PageKey
  onChange: (k: PageKey) => void
  overview: Overview | null
  account: User | null
  onLogin: () => void
  onLogout: () => void
}) {
  const lvl = overview?.level
  return (
    <aside className="sidebar">
      <div className="brand">
        <div className="brand-mark">✦</div>
        <div className="brand-text">
          <div className="brand-title">LifeOS</div>
          <div className="brand-sub">Multi-Agent</div>
        </div>
      </div>

      <div className="nav-label">工作台</div>
      {NAV.map((n) => (
        <button
          key={n.key}
          className={`nav-item ${current === n.key ? 'active' : ''}`}
          onClick={() => onChange(n.key)}
        >
          <span className="nav-ico">{n.icon}</span>
          <span className="nav-text">{n.label}</span>
          {n.key === 'agents' && overview && (
            <span className="nav-badge">{overview.agents.length}</span>
          )}
        </button>
      ))}

      <div className="nav-label mt-16">系统</div>
      {SYSTEM.map((n) => (
        <button
          key={n.key}
          className={`nav-item ${current === n.key ? 'active' : ''}`}
          onClick={() => onChange(n.key)}
        >
          <span className="nav-ico">{n.icon}</span>
          <span className="nav-text">{n.label}</span>
        </button>
      ))}

      <div className="sidebar-user">
        <div className="su-avatar">{account ? (overview?.user.avatar ?? '·') : '○'}</div>
        <div className="su-main">
          <div className="su-name">{account ? account.name || account.email : '本地体验'}</div>
          <div className="su-sub">{account ? account.email : '未登录'}</div>
        </div>
        {account ? (
          <button className="su-btn" onClick={onLogout} title="退出登录">
            ⏻
          </button>
        ) : (
          <button className="su-btn" onClick={onLogin} title="登录 / 注册">
            →
          </button>
        )}
      </div>

      <div className="sidebar-foot">
        <div className="k">当前等级</div>
        <div className="v">
          Lv.{lvl?.level ?? '-'} {lvl?.level_name ?? ''}
        </div>
        <div className="bar sm mt-8">
          <i style={{ width: `${lvl?.progress ?? 0}%` }} />
        </div>
        <div className="k mt-4">
          {lvl ? `${lvl.xp_in_level} / ${lvl.xp_for_next} XP` : '加载中'}
        </div>
      </div>
    </aside>
  )
}
