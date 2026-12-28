/** Select a named client on a runtime artifacts URL; the URL is unchanged without a client. */
export function artifactUrlForClient(url: string, client?: string): string {
  if (!client) return url
  const target = new URL(url)
  target.searchParams.set('client', client)
  return target.toString()
}
