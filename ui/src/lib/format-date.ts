/**
 * Shared date formatting utilities.
 */

/** Returns relative time string: "just now", "5m ago", "2h ago", "3d ago", or locale date. */
export function formatRelativeTime(iso: string | null | undefined): string {
  if (!iso) return '-'
  const date = new Date(iso)
  const now = new Date()
  const diffMs = now.getTime() - date.getTime()
  const seconds = Math.floor(diffMs / 1000)
  if (seconds < 60) return 'just now'
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes}m ago`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours}h ago`
  const days = Math.floor(hours / 24)
  if (days < 7) return `${days}d ago`
  return date.toLocaleDateString()
}

/** Returns absolute date string: "Apr 6, 2026 14:23". */
export function formatAbsoluteDate(iso: string | null | undefined): string {
  if (!iso) return '-'
  const date = new Date(iso)
  return date.toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}

/** Returns duration string between two ISO dates: "<1s", "45s", "3m 12s", "1h 15m". */
export function formatDuration(started: string | null, finished: string | null): string {
  if (!started) return '-'
  const start = new Date(started)
  const end = finished ? new Date(finished) : new Date()
  const diffMs = end.getTime() - start.getTime()
  if (diffMs < 1000) return '<1s'
  const seconds = Math.floor(diffMs / 1000)
  if (seconds < 60) return `${seconds}s`
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes}m ${seconds % 60}s`
  return `${Math.floor(minutes / 60)}h ${minutes % 60}m`
}
