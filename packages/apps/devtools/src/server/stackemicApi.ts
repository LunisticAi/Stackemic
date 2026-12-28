import type { IncomingMessage, ServerResponse } from 'node:http'

import { handleStackemicRequest } from '../../stackemicMiddleware.js'

export async function stackemicApiHandler(
  req: IncomingMessage,
  res: ServerResponse,
  next: () => void,
  options: { allowedHosts?: readonly string[] } = {},
): Promise<void> {
  await handleStackemicRequest(req, res, next, options)
}
