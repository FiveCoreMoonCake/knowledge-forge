/**
 * Daemon API client. Iron Law 1 & 9: zero business state is stored in localStorage;
 * all reads and edit intents go directly to the local KnowledgeForge daemon.
 */
export async function apiGet<T = any>(path: string): Promise<T> {
  const res = await fetch(path, { credentials: 'same-origin' })
  const json = await res.json()
  if (!json.ok) throw new Error(json.error?.message || 'API request failed')
  return json.data as T
}

export async function apiPost<T = any>(path: string, body: Record<string, unknown>): Promise<T> {
  const res = await fetch(path, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  const json = await res.json()
  if (!json.ok) throw new Error(json.error?.message || 'API update failed')
  return json.data as T
}

export function assetImgUrl(fileRelPath: string): string {
  // ".kb/sources/<doc_id>/assets/<filename>" -> "/api/studio/asset-file/<doc_id>/<filename>"
  const m = /\.kb\/sources\/([^/]+)\/assets\/([^/]+)$/.exec(fileRelPath)
  if (!m) return ''
  return `/api/studio/asset-file/${encodeURIComponent(m[1]!)}/${encodeURIComponent(m[2]!)}`
}
