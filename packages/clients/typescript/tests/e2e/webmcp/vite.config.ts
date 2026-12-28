import path from 'node:path'

import { defineConfig } from 'vite'
import { stackemic } from '../../../src/vite.js'
import { webmcp } from '@lunisticai/stackemic-webmcp'

export default defineConfig({
  root: __dirname,
  plugins: [
    stackemic({
      projectKey: process.env.STACKEMIC_WEBMCP_PROJECT_KEY || 'typescript-webmcp-e2e',
      plugins: [webmcp({ surface: 'public' })],
    }),
    {
      name: 'webmcp-origin-trial',
      transformIndexHtml() {
        const token = process.env.STACKEMIC_WEBMCP_ORIGIN_TRIAL_TOKEN
        return token
          ? [{ tag: 'meta', attrs: { 'http-equiv': 'origin-trial', content: token }, injectTo: 'head-prepend' as const }]
          : []
      },
    },
  ],
  server: {
    headers: {
      'Origin-Agent-Cluster': '?1',
      'Permissions-Policy': 'tools=(self)',
    },
    proxy: {
      '/api': `http://127.0.0.1:${process.env.STACKEMIC_WEBMCP_BACKEND_PORT || '8765'}`,
    },
  },
  resolve: {
    alias: {
      '@lunisticai/stackemic/browser': path.resolve(__dirname, '../../../src/browser.ts'),
      '@lunisticai/stackemic-webmcp': path.resolve(__dirname, '../../../../../adapters/webmcp/client/typescript/src/index.ts'),
    },
  },
  cacheDir: path.resolve(process.env.STACKEMIC_CACHE_DIR || __dirname, 'vite'),
})
