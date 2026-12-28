import { webmcp } from 'stackemic'

declare global {
  interface Window {
    __stackemicWebMCP: {
      supported: boolean
      toolNames: readonly string[]
      tools: readonly string[]
      tool: unknown
      dispose: () => void
    }
  }
}

const ready = document.querySelector('[data-webmcp-ready]') as HTMLOutputElement

window.__stackemicWebMCP = {
  supported: webmcp.supported,
  toolNames: webmcp.toolNames,
  tools: [],
  tool: undefined,
  dispose: webmcp.dispose,
}

webmcp.ready.then(async () => {
  const tools = await (document as any).modelContext.getTools()
  ready.dataset.webmcpReady = 'true'
  window.__stackemicWebMCP.tools = tools.map((tool: { name: string }) => tool.name)
  window.__stackemicWebMCP.tool = tools.find((tool: { name: string }) => tool.name === 'Echo.echo')
}).catch(() => {
  ready.dataset.webmcpReady = 'error'
})
