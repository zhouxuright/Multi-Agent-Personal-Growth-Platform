import { useEffect, useState } from 'react'

interface BipEvent extends Event {
  prompt: () => Promise<void>
  userChoice: Promise<{ outcome: 'accepted' | 'dismissed' }>
}

const DISMISS_KEY = 'lifeos.install.dismissed'

function isStandalone(): boolean {
  return (
    window.matchMedia('(display-mode: standalone)').matches ||
    (window.navigator as unknown as { standalone?: boolean }).standalone === true
  )
}

export default function PwaBar() {
  const [bip, setBip] = useState<BipEvent | null>(null)
  const [offline, setOffline] = useState(!navigator.onLine)
  const [dismissed, setDismissed] = useState(() => localStorage.getItem(DISMISS_KEY) === '1')
  const [standalone, setStandalone] = useState(isStandalone)

  useEffect(() => {
    const onBip = (e: Event) => {
      e.preventDefault()
      setBip(e as BipEvent)
    }
    const onInstalled = () => {
      setBip(null)
      setStandalone(true)
    }
    const onOnline = () => setOffline(false)
    const onOffline = () => setOffline(true)

    window.addEventListener('beforeinstallprompt', onBip)
    window.addEventListener('appinstalled', onInstalled)
    window.addEventListener('online', onOnline)
    window.addEventListener('offline', onOffline)
    return () => {
      window.removeEventListener('beforeinstallprompt', onBip)
      window.removeEventListener('appinstalled', onInstalled)
      window.removeEventListener('online', onOnline)
      window.removeEventListener('offline', onOffline)
    }
  }, [])

  const install = async () => {
    if (!bip) return
    await bip.prompt()
    const { outcome } = await bip.userChoice
    if (outcome === 'accepted') setBip(null)
  }

  const hide = () => {
    localStorage.setItem(DISMISS_KEY, '1')
    setDismissed(true)
  }

  if (offline) {
    return (
      <div className="pwa-bar offline">
        <span>⚡</span>
        <span>离线中 · 已加载的数据仍可浏览，写操作将在恢复后生效</span>
      </div>
    )
  }

  if (!bip || dismissed || standalone) return null

  return (
    <div className="pwa-bar">
      <span>📲</span>
      <span className="pwa-text">把 LifeOS 装到桌面，像原生应用一样打开</span>
      <button className="btn btn-xs" onClick={install}>
        安装
      </button>
      <button className="btn btn-ghost btn-xs" onClick={hide}>
        ✕
      </button>
    </div>
  )
}
