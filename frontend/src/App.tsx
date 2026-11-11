import { useCallback, useEffect, useState } from 'react'
import { api, authStore, UNAUTHORIZED_EVENT } from './api'
import type { AuthStatus, Overview, User } from './types'
import Sidebar from './components/Sidebar'
import type { PageKey } from './components/Sidebar'
import { ToastProvider } from './components/Toast'
import NotificationBell from './components/NotificationBell'
import PwaBar from './components/PwaBar'
import CommandPalette from './components/CommandPalette'
import Dashboard from './pages/Dashboard'
import Agents from './pages/Agents'
import GoalsTasks from './pages/GoalsTasks'
import Habits from './pages/Habits'
import Review from './pages/Review'
import Interview from './pages/Interview'
import Simulate from './pages/Simulate'
import EvalLab from './pages/EvalLab'
import CostWatch from './pages/CostWatch'
import KnowledgePanel from './components/KnowledgePanel'
import Backup from './pages/Backup'
import Login from './pages/Login'
import { OPEN_CONV_EVENT } from './utils'
import type { OpenConvDetail } from './utils'

const TITLES: Record<PageKey, { title: string; sub: string }> = {
  dashboard: { title: '总览', sub: '你的成长系统正在实时运转' },
  agents: { title: 'Agent 团队', sub: '5 位领域 Agent，围绕你的事件自动协作' },
  goals: { title: '目标与任务', sub: '目标拆解为任务，进度自动同步' },
  habits: { title: '习惯引擎', sub: '连续性比强度更重要' },
  review: { title: '日志与复盘', sub: '记录 → 洞察 → 调整，闭环在这里完成' },
  interview: { title: '主动访谈', sub: 'Agent 从数据缺口生成问题，点一下就把缺口补上' },
  simulate: { title: '沙盘推演', sub: '正向外推看结果，反向求解要投入' },
  eval: { title: '行为评测', sub: '26 条固定用例，把「路由对不对」变成可回归的数字' },
  cost: { title: '成本看板', sub: '花了多少钱、降级了几次、哪个 Agent 最贵' },
  knowledge: { title: '知识库', sub: '分块 → 向量 → 混合检索 → 重排，全流程可调试' },
  backup: { title: '数据备份', sub: '你产生的数据，随时可以带走' },
}

const PAGES: PageKey[] = [
  'dashboard',
  'agents',
  'goals',
  'habits',
  'review',
  'interview',
  'simulate',
  'eval',
  'cost',
  'knowledge',
  'backup',
]

/** 支持 PWA 快捷方式深链：/?page=habits */
function initialPage(): PageKey {
  const p = new URLSearchParams(window.location.search).get('page')
  return p && (PAGES as string[]).includes(p) ? (p as PageKey) : 'dashboard'
}

export default function App() {
  const [page, setPage] = useState<PageKey>(initialPage)
  const [overview, setOverview] = useState<Overview | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [cmdOpen, setCmdOpen] = useState(false)
  // Handoff 卡片点击「查看对方会话」时，跨页跳到这里
  const [focusConv, setFocusConv] = useState<OpenConvDetail | null>(null)
  // 鉴权状态：status 决定「不登录能不能用」，me 决定侧栏显示谁
  const [status, setStatus] = useState<AuthStatus | null>(null)
  const [me, setMe] = useState<User | null>(null)
  const [authReady, setAuthReady] = useState(false)
  // 本地体验模式下主动点了「登录」，也要能把登录页调出来
  const [wantLogin, setWantLogin] = useState(false)

  const load = useCallback(async () => {
    try {
      const d = await api.overview()
      setOverview(d)
      setError(null)
    } catch (e: any) {
      setError(e.message || '无法连接后端服务')
    } finally {
      setLoading(false)
    }
  }, [])

  /**
   * 启动时先问一次「这个部署要不要登录」，再决定是否用本地令牌换身份。
   *
   * 顺序不能反：先拿令牌换身份的话，令牌过期会走 401 分支，
   * 而这时候还不知道当前是不是强制鉴权模式，没法判断该不该跳登录页。
   */
  useEffect(() => {
    let alive = true
    ;(async () => {
      try {
        const s = await api.authStatus()
        if (!alive) return
        setStatus(s)
        if (authStore.get()) {
          try {
            const u = await api.authMe()
            if (alive) setMe(u)
          } catch {
            // 令牌过期 / 账号被停用：清掉，当作未登录
            authStore.clear()
          }
        }
      } catch {
        // 后端没起来：交给下面的「无法连接」卡片提示，不要卡在加载态
      } finally {
        if (alive) setAuthReady(true)
      }
    })()
    return () => {
      alive = false
    }
  }, [])

  // 任何请求返回 401 都会广播，这里统一处理：清身份、回登录页
  useEffect(() => {
    const onUnauthorized = () => {
      setMe(null)
      setOverview(null)
      setError(null)
    }
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized)
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized)
  }, [])

  useEffect(() => {
    load()
  }, [load])

  useEffect(() => {
    if (page === 'dashboard') load()
  }, [page, load])

  // ⌘K / Ctrl+K 唤起命令面板
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        setCmdOpen((v) => !v)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  // Handoff 转交卡片 → 跳到目标 Agent 的会话
  useEffect(() => {
    const onOpen = (e: Event) => {
      const detail = (e as CustomEvent<OpenConvDetail>).detail
      if (!detail?.agentCode) return
      setFocusConv(detail)
      setPage('agents')
    }
    window.addEventListener(OPEN_CONV_EVENT, onOpen)
    return () => window.removeEventListener(OPEN_CONV_EVENT, onOpen)
  }, [])

  const meta = TITLES[page]

  const handleLogin = (u: User) => {
    setMe(u)
    setWantLogin(false)
    // 换身份之后必须重拉：上一个人的看板还在 state 里
    setLoading(true)
    setOverview(null)
    load()
  }

  const handleLogout = async () => {
    try {
      // 让后端把 last_login 之类的痕迹清掉；失败也不该卡住退出
      await api.logout()
    } catch {
      /* 令牌已经无效时这里会 401，忽略即可 */
    }
    authStore.clear()
    setMe(null)
    setOverview(null)
    setLoading(true)
    load()
  }

  // 强制鉴权模式下没登录 = 什么都看不到；本地体验模式下只有主动点了登录才出登录页
  const showLogin = !!status?.required && !me ? true : wantLogin && !me

  if (!authReady) {
    return (
      <div className="auth-wrap">
        <div className="auth-card">
          <div className="skeleton" style={{ height: 34, width: 160 }} />
          <div className="skeleton mt-16" style={{ height: 40 }} />
          <div className="skeleton mt-12" style={{ height: 40 }} />
          <div className="skeleton mt-16" style={{ height: 42 }} />
        </div>
      </div>
    )
  }

  if (showLogin) {
    return (
      <ToastProvider>
        <Login
          status={status}
          onDone={handleLogin}
          onSkip={status?.required ? undefined : () => setWantLogin(false)}
        />
      </ToastProvider>
    )
  }

  return (
    <ToastProvider>
      <div className="app">
        <Sidebar
          current={page}
          onChange={setPage}
          overview={overview}
          account={me}
          onLogin={() => setWantLogin(true)}
          onLogout={handleLogout}
        />

        <main className="main">
          <div className="topbar">
            <div>
              <div className="page-title">{meta.title}</div>
              <div className="page-sub">{meta.sub}</div>
            </div>
            <div className="topbar-right">
              {overview && (
                <>
                  <button className="cmdk-trigger" onClick={() => setCmdOpen(true)} title="⌘K">
                    <span>⌘K</span>
                    <span className="cmdk-trigger-txt">问点什么…</span>
                  </button>
                  <NotificationBell onActivity={load} />
                  <span className="pill">
                    🔥 连续 <b style={{ color: '#fbbf24' }}>{overview.streak}</b> 天
                  </span>
                  <span className={`pill ${overview.llm_enabled ? 'live' : ''}`}>
                    <span
                      className="dot"
                      style={{ background: overview.llm_enabled ? '#34d399' : '#8b90a6' }}
                    />
                    {overview.llm_enabled ? 'LLM 推理' : '规则引擎'}
                  </span>
                  <div className="avatar">{overview.user.avatar}</div>
                </>
              )}
            </div>
          </div>

          {loading && (
            <div className="grid grid-4">
              {[1, 2, 3, 4].map((i) => (
                <div key={i} className="skeleton" style={{ height: 118 }} />
              ))}
            </div>
          )}

          {error && !loading && (
            <div className="card" style={{ borderColor: 'rgba(248,113,113,0.3)' }}>
              <div className="bold mb-8">⚠️ 无法连接后端</div>
              <div className="small muted mb-12">
                {error} · 请确认后端服务已启动（本地开发看 127.0.0.1:8000，容器部署看 api 容器日志）
              </div>
              <button className="btn" onClick={load}>
                重新连接
              </button>
            </div>
          )}

          {!loading && !error && overview && (
            <>
              {page === 'dashboard' && (
                <Dashboard data={overview} refresh={load} onGoAgents={() => setPage('agents')} />
              )}
              {page === 'agents' && (
                <Agents
                  agents={overview.agents}
                  refresh={load}
                  focus={focusConv}
                  onFocusConsumed={() => setFocusConv(null)}
                />
              )}
              {page === 'goals' && <GoalsTasks refresh={load} />}
              {page === 'habits' && <Habits refresh={load} />}
              {page === 'review' && <Review refresh={load} agents={overview.agents} />}
              {page === 'interview' && <Interview agents={overview.agents} refresh={load} />}
              {page === 'simulate' && <Simulate />}
              {page === 'eval' && <EvalLab />}
              {page === 'cost' && <CostWatch />}
              {page === 'knowledge' && <KnowledgePanel />}
              {page === 'backup' && <Backup refresh={load} />}
            </>
          )}
        </main>
      </div>
      {overview && (
        <CommandPalette
          open={cmdOpen}
          onClose={() => setCmdOpen(false)}
          onNavigate={setPage}
          agents={overview.agents}
          onActivity={load}
        />
      )}
      <PwaBar />
    </ToastProvider>
  )
}
