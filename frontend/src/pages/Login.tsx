import { useEffect, useRef, useState } from 'react'
import { api, authStore } from '../api'
import type { AuthStatus, User } from '../types'

type Mode = 'login' | 'register'

/**
 * 登录 / 注册页。
 *
 * 只在「需要登录但没登录」时挡住整个应用（`AUTH_REQUIRED=true`）。
 * 本地自用没开强制鉴权时，这个页面是可选的——侧栏底部有个入口，
 * 想分账号用就登进去，不想就继续以 1 号身份体验。
 *
 * 不做「记住密码」：令牌本身存在 localStorage 里，刷新不掉线就够了。
 * 也不做「找回密码」——那需要发信通道，是唯一还没做的账号必备功能。
 */
export default function Login({
  status,
  onDone,
  onSkip,
}: {
  status: AuthStatus | null
  onDone: (user: User) => void
  onSkip?: () => void
}) {
  const [mode, setMode] = useState<Mode>('login')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const emailRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    emailRef.current?.focus()
  }, [])

  const switchMode = (m: Mode) => {
    setMode(m)
    // 切 tab 不清错误提示，用户会以为是新页面的报错
    setError('')
  }

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (busy) return
    setError('')

    const mail = email.trim().toLowerCase()
    if (!mail.includes('@')) {
      setError('邮箱格式不正确')
      return
    }
    if (mode === 'register' && password.length < 8) {
      setError('密码至少 8 位')
      return
    }
    if (!password) {
      setError('请输入密码')
      return
    }

    setBusy(true)
    try {
      const res =
        mode === 'login'
          ? await api.login(mail, password)
          : await api.register(mail, password, name.trim())
      // 先落盘再回调：onDone 里会立刻发一次 overview，
      // 令牌还没写进 localStorage 的话那次请求会以匿名身份发出去
      authStore.set(res.token)
      onDone(res.user)
    } catch (err: any) {
      setError(err.message || '请求失败')
    } finally {
      setBusy(false)
    }
  }

  const days = status ? Math.round(status.token_ttl / 86400) : 7

  return (
    <div className="auth-wrap">
      <form className="auth-card" onSubmit={submit}>
        <div className="auth-brand">
          <div className="brand-mark">✦</div>
          <div>
            <div className="auth-title">LifeOS</div>
            <div className="auth-sub">多 Agent 个人成长系统</div>
          </div>
        </div>

        <div className="auth-tabs">
          <button
            type="button"
            className={`auth-tab ${mode === 'login' ? 'active' : ''}`}
            onClick={() => switchMode('login')}
          >
            登录
          </button>
          <button
            type="button"
            className={`auth-tab ${mode === 'register' ? 'active' : ''}`}
            onClick={() => switchMode('register')}
            disabled={status ? !status.register_open : false}
          >
            创建账号
          </button>
        </div>

        <label className="auth-field">
          <span>邮箱</span>
          <input
            ref={emailRef}
            type="email"
            autoComplete="username"
            placeholder="you@example.com"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
          />
        </label>

        <label className="auth-field">
          <span>密码</span>
          <input
            type="password"
            autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
            placeholder={mode === 'register' ? '至少 8 位' : '输入密码'}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </label>

        {mode === 'register' && (
          <label className="auth-field">
            <span>昵称（可留空）</span>
            <input
              type="text"
              autoComplete="nickname"
              placeholder="怎么称呼你"
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
          </label>
        )}

        {error && <div className="auth-error">{error}</div>}

        <button type="submit" className="btn btn-primary auth-submit" disabled={busy}>
          {busy ? '处理中…' : mode === 'login' ? '登录' : '注册并进入'}
        </button>

        <div className="auth-note">
          {mode === 'register'
            ? '注册后会给你一套内置触发规则，其余数据从零开始。'
            : `登录状态保持 ${days} 天，过期需要重新登录。`}
        </div>

        {!status?.required && onSkip && (
          <button type="button" className="auth-skip" onClick={onSkip}>
            先以本地身份进去看看 →
          </button>
        )}
      </form>

      <div className="auth-foot">
        每个账号的数据互不可见：目标、任务、习惯、日志、对话、知识库都按账号隔离。
      </div>
    </div>
  )
}
