/* LifeOS Service Worker —— 应用外壳预缓存 + 静态资源 stale-while-revalidate
 * 设计原则：
 *  1. /api 一律走网络，绝不缓存业务数据（避免看到过期的任务/通知）
 *  2. 导航请求 network-first，断网时回落到预缓存的外壳，保证仍能打开
 *  3. 构建产物（带 hash）stale-while-revalidate，二次访问秒开
 */
const VERSION = 'lifeos-v1'
const SHELL_CACHE = `${VERSION}-shell`
const ASSET_CACHE = `${VERSION}-assets`

const SHELL_URLS = [
  '/',
  '/index.html',
  '/manifest.webmanifest',
  '/icon-192.png',
  '/icon-512.png',
  '/icon-maskable-512.png',
  '/apple-touch-icon.png',
]

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches
      .open(SHELL_CACHE)
      .then((cache) => cache.addAll(SHELL_URLS.map((u) => new Request(u, { cache: 'reload' }))))
      .then(() => self.skipWaiting())
      .catch(() => self.skipWaiting())
  )
})

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter((k) => !k.startsWith(VERSION))
            .map((k) => caches.delete(k))
        )
      )
      .then(() => self.clients.claim())
  )
})

self.addEventListener('message', (event) => {
  if (event.data === 'SKIP_WAITING') self.skipWaiting()
})

function offlineEnvelope() {
  return new Response(
    JSON.stringify({
      success: false,
      code: 503,
      message: '离线状态：本地后端未连接，请恢复网络或启动 FastAPI',
      data: null,
    }),
    { status: 503, headers: { 'Content-Type': 'application/json; charset=utf-8' } }
  )
}

async function networkFirstNavigation(request) {
  try {
    const fresh = await fetch(request)
    const cache = await caches.open(SHELL_CACHE)
    cache.put('/index.html', fresh.clone())
    return fresh
  } catch {
    const cached = (await caches.match('/index.html')) || (await caches.match('/'))
    return cached || new Response('离线且无缓存', { status: 503 })
  }
}

async function staleWhileRevalidate(request) {
  const cache = await caches.open(ASSET_CACHE)
  const cached = await cache.match(request)
  const network = fetch(request)
    .then((res) => {
      if (res && res.status === 200 && res.type === 'basic') cache.put(request, res.clone())
      return res
    })
    .catch(() => null)
  return cached || (await network) || new Response('', { status: 504 })
}

self.addEventListener('fetch', (event) => {
  const { request } = event
  if (request.method !== 'GET') return

  const url = new URL(request.url)
  if (url.origin !== self.location.origin) return

  // 业务接口：纯网络
  if (url.pathname.startsWith('/api')) {
    event.respondWith(fetch(request).catch(() => offlineEnvelope()))
    return
  }

  // 页面导航
  if (request.mode === 'navigate') {
    event.respondWith(networkFirstNavigation(request))
    return
  }

  // 静态资源
  event.respondWith(staleWhileRevalidate(request))
})
