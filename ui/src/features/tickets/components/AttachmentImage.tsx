import { useEffect, useState } from 'react'
import { apiClient } from '@/lib/api-client'

/**
 * One ticket attachment rendered as an image. The proxy endpoint
 * (`/projects/{pid}/tickets/{ext}/attachments/{name}`) is JWT-gated, and a plain
 * `<img src>` cannot carry the Authorization header — so we fetch the bytes with
 * the authenticated apiClient and render them from an object URL (revoked on
 * unmount). ticketing-service streams them from the source under the owner's key.
 */
export function AttachmentImage({
  projectId,
  externalId,
  filename,
  className,
}: {
  projectId: string
  externalId: string
  filename: string
  className?: string
}) {
  const [src, setSrc] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)

  // No state reset here: the parent keys this component by attachment identity,
  // so a different image means a fresh mount with clean state.
  useEffect(() => {
    let objectUrl: string | null = null
    let cancelled = false
    apiClient
      .get(
        `/projects/${projectId}/tickets/${externalId}/attachments/${encodeURIComponent(filename)}`,
        { responseType: 'blob' },
      )
      .then((res) => {
        if (cancelled) return
        objectUrl = URL.createObjectURL(res.data as Blob)
        setSrc(objectUrl)
      })
      .catch(() => {
        if (!cancelled) setFailed(true)
      })
    return () => {
      cancelled = true
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    }
  }, [projectId, externalId, filename])

  if (failed) {
    return (
      <span className="text-xs text-muted-foreground">
        [image unavailable: {filename}]
      </span>
    )
  }
  if (!src) {
    return (
      <span className="text-xs text-muted-foreground">Loading {filename}…</span>
    )
  }
  return <img src={src} alt={filename} className={className} />
}
