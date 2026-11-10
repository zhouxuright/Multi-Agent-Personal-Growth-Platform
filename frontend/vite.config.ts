import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

const proxy = {
  '/api': {
    target: 'http://127.0.0.1:8000',
    changeOrigin: true,
  },
}

export default defineConfig({
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    port: 5173,
    proxy,
  },
  // preview 用于验证生产构建（含 PWA / Service Worker），代理需单独声明
  preview: {
    host: '127.0.0.1',
    port: 4173,
    proxy,
  },
  build: {
    chunkSizeWarningLimit: 700,
    rollupOptions: {
      output: {
        // 图表库（含 d3 依赖）体积大且变动少，单独切块以利长期缓存
        manualChunks(id: string) {
          if (!id.includes('node_modules')) return
          if (/recharts|d3-|victory|internmap|decimal\.js/.test(id)) return 'charts'
          return 'vendor'
        },
      },
    },
  },
})
