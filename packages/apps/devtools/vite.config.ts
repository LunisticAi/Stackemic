import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import { artifactsMiddleware } from './stackemicMiddleware'

const desiredPort = Number(process.env.PORT || process.env.STACKEMIC_DEVTOOLS_PORT || 5174)

export default defineConfig(() => ({
  plugins: [react(), artifactsMiddleware(), tailwindcss()],
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    assetsDir: 'ui/assets',
  },
  server: {
    port: desiredPort,
    strictPort: true,
    host: '127.0.0.1',
    allowedHosts: ['localhost', '127.0.0.1'],
  },
  resolve: {
    dedupe: ['react', 'react-dom', 'react-aria-components'],
    tsconfigPaths: true,
  },
}))
