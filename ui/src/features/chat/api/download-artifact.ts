import { apiClient } from '@/lib/api-client'

/**
 * Download one agent-produced artifact to the user's machine.
 *
 * Fetches the bytes through the owner-authenticated endpoint (the axios JWT
 * interceptor attaches the session token — there is no public/shareable link),
 * then triggers a browser save via a transient object URL. Throws on a non-2xx
 * so the caller can surface the failure.
 */
export async function downloadArtifact(
  conversationId: string,
  artifactId: string,
  filename: string,
): Promise<void> {
  const url = await fetchArtifactBlobUrl(conversationId, artifactId)
  try {
    const a = document.createElement('a')
    a.href = url
    a.download = filename || 'download'
    document.body.appendChild(a)
    a.click()
    a.remove()
  } finally {
    URL.revokeObjectURL(url)
  }
}

/**
 * Fetch one artifact's bytes through the owner-authenticated endpoint and
 * return an object URL for display (e.g. an inline `<img>` for an image
 * artifact). The endpoint requires the session JWT — a raw `<img src>` to it
 * would be unauthenticated — so the bytes are fetched via the axios client and
 * wrapped in a blob URL. The CALLER owns the URL and must revoke it
 * (`URL.revokeObjectURL`) when the element unmounts, or it leaks.
 */
export async function fetchArtifactBlobUrl(
  conversationId: string,
  artifactId: string,
): Promise<string> {
  const resp = await apiClient.get<Blob>(
    `/conversations/${encodeURIComponent(conversationId)}/artifacts/${encodeURIComponent(artifactId)}/download`,
    { responseType: 'blob' },
  )
  return URL.createObjectURL(resp.data)
}
