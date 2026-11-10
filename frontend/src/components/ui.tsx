import type { ReactNode } from 'react'

export function Drawer({
  open,
  onClose,
  children,
}: {
  open: boolean
  onClose: () => void
  children: ReactNode
}) {
  if (!open) return null
  return (
    <>
      <div className="overlay" onClick={onClose} />
      <div className="drawer">{children}</div>
    </>
  )
}

export function Modal({
  open,
  onClose,
  title,
  children,
  wide = false,
}: {
  open: boolean
  onClose: () => void
  title: string
  children: ReactNode
  // 批量预览这类一行要放四五个控件的场景，520px 太窄了
  wide?: boolean
}) {
  if (!open) return null
  return (
    <>
      <div className="overlay" onClick={onClose} />
      <div className={`modal ${wide ? 'modal-wide' : ''}`}>
        <div className="flex items-center justify-between mb-16">
          <div className="bold" style={{ fontSize: 15 }}>
            {title}
          </div>
          <button className="btn btn-ghost btn-xs" onClick={onClose}>
            ✕
          </button>
        </div>
        {children}
      </div>
    </>
  )
}

export function StatCard({
  icon,
  label,
  value,
  unit,
  foot,
  accent,
}: {
  icon: string
  label: string
  value: ReactNode
  unit?: string
  foot?: ReactNode
  accent?: string
}) {
  return (
    <div className="card stat">
      <div className="stat-top">
        <span>{label}</span>
        <span
          className="stat-ico"
          style={accent ? { background: `${accent}1f`, color: accent } : undefined}
        >
          {icon}
        </span>
      </div>
      <div className="stat-value" style={accent ? { color: accent } : undefined}>
        {value}
        {unit && <small>{unit}</small>}
      </div>
      <div className="stat-foot">{foot}</div>
    </div>
  )
}
