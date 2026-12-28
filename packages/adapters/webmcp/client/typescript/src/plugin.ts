import type { StackemicClientArtifacts } from '@lunisticai/stackemic/browser'
import type { StackemicClientPlugin } from '@lunisticai/stackemic/sdk'

import { createWebMCPController } from './controller.js'
import type { StackemicWebMCPController, StackemicWebMCPTool } from './controller.js'
import { validateWebMCPArtifact } from './artifacts.js'

export interface StackemicWebMCPOptions {
  surface?: string
  exposedTo?: readonly string[]
}

export type StackemicWebMCPPluginResult = { webmcp: StackemicWebMCPController }

type AnyArtifacts = StackemicClientArtifacts

export function webmcp(
  options: StackemicWebMCPOptions = {},
): StackemicClientPlugin<AnyArtifacts, StackemicWebMCPPluginResult> {
  const surface = options.surface ?? 'default'
  return {
    name: `webmcp:${surface}`,
    generatedImport: {
      module: '@lunisticai/stackemic-webmcp',
      exportName: 'webmcp',
      arguments: [options],
    },
    generation: {
      exports: ['webmcp'],
      resultType: {
        module: '@lunisticai/stackemic-webmcp',
        exportName: 'StackemicWebMCPPluginResult',
        typeArguments: [],
      },
    },
    validateArtifacts(artifacts) {
      validateWebMCPArtifact(artifacts, surface)
    },
    create(context) {
      return { webmcp: createWebMCPController(context, options) }
    },
  }
}

export const StackemicWebMCP: StackemicClientPlugin<AnyArtifacts, StackemicWebMCPPluginResult> = {
  ...webmcp(),
  generatedImport: {
    module: '@lunisticai/stackemic-webmcp',
    exportName: 'StackemicWebMCP',
  },
}

export type { StackemicWebMCPTool }
export default StackemicWebMCP
