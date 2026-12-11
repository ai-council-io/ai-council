import type { Tone } from '../lib/ticket-presentation'

/** Render a small pill. */
export function StatusPill({
  tone,
  title,
}: {
  tone: Tone
  title?: string
}) {
  return (
    <span
      className={`inline-block rounded px-2 py-0.5 text-xs font-medium ${tone.cls}`}
      title={title}
    >
      {tone.label}
    </span>
  )
}
