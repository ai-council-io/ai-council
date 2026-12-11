/** Relative-time formatter — kept in-file to avoid pulling in date-fns/dayjs
 *  for one helper. Renders only the largest non-zero unit; matches the
 *  shell-script aesthetic used across the workspace surfaces. */
export function formatRelative(epochSeconds: number): string {
  if (!epochSeconds) return '—'
  const deltaSec = Math.max(0, Math.floor(Date.now() / 1000) - epochSeconds)
  if (deltaSec < 5) return 'just now'
  if (deltaSec < 60) return `${deltaSec}s ago`
  const m = Math.floor(deltaSec / 60)
  if (m < 60) return `${m}m ago`
  const h = Math.floor(m / 60)
  if (h < 48) return `${h}h ago`
  const d = Math.floor(h / 24)
  return `${d}d ago`
}
