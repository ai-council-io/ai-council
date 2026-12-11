/**
 * One metric's last hour, beside its current value.
 *
 * FORM: small multiples, one series each — not three lines in one box. All three
 * metrics are percentages, so a single shared axis would be legal, but three
 * overlapping traces in a ~90px table cell are unreadable. One series per
 * sparkline also means no legend is needed: the `cpu`/`mem`/`dsk` label beside it
 * is the title.
 *
 * COLOUR: the status tone of the CURRENT value, so the trace and the number can
 * never disagree. Measured, not chosen by eye — `dataviz/scripts/validate_palette.js`:
 *
 *   amber-500 + red-600 (light) → CVD ΔE 19.2, normal-vision ΔE 24.1 PASS,
 *                                 contrast 2.09:1 WARN
 *   amber-600 + red-600 (light) → contrast PASS but normal-vision ΔE 14.4,
 *                                 a HARD FAIL: the two are indistinguishable
 *                                 even with full colour vision
 *
 * So amber-500 stays. Do NOT "fix" it to amber-600 — that trades a WARN whose
 * relief is already in place for a failure that cannot be relieved. The relief:
 * every trace ships a visible text label AND its numeric percentage in text
 * tokens, so identity and value never depend on the colour. Dark mode
 * (amber-400 + red-500 on the dark surface) passes every check.
 */
import type { Severity } from './vm-resources.lib'

const STROKE: Record<Severity, string> = {
  crit: 'stroke-red-600 dark:stroke-red-500',
  warn: 'stroke-amber-500 dark:stroke-amber-400',
  ok: 'stroke-muted-foreground/50',
}

const FILL: Record<Severity, string> = {
  crit: 'fill-red-600/15 dark:fill-red-500/20',
  warn: 'fill-amber-500/15 dark:fill-amber-400/20',
  ok: 'fill-muted-foreground/10',
}

const W = 56
const H = 12

export function VmSparkline({
  values,
  severity,
  label,
}: {
  /** Percentages, oldest first. */
  values: number[]
  severity: Severity
  label: string
}) {
  // One point is not a trend. Rendering a dot would imply a shape that does not
  // exist yet — a VM whose agent updated a minute ago has exactly one sample.
  if (values.length < 2) {
    return <span className="inline-block shrink-0" style={{ width: W, height: H }} />
  }

  const step = W / (values.length - 1)
  // Fixed 0..100 domain, never auto-scaled to the data: an auto-scaled sparkline
  // makes 2 % noise look like a crisis, and makes two rows incomparable.
  const y = (v: number) => H - (Math.min(100, Math.max(0, v)) / 100) * H
  const points = values.map((v, i) => `${(i * step).toFixed(1)},${y(v).toFixed(1)}`)
  const line = `M${points.join(' L')}`
  // Area closes to the BASELINE, so the ink is proportional to the value.
  const area = `${line} L${W},${H} L0,${H} Z`

  const last = values[values.length - 1]
  const min = Math.min(...values)
  const max = Math.max(...values)

  return (
    <svg
      className="shrink-0 overflow-visible"
      width={W}
      height={H}
      viewBox={`0 0 ${W} ${H}`}
      role="img"
      aria-label={`${label} last hour: now ${last}%, low ${min}%, high ${max}%`}
    >
      {/* The hover readout lives here rather than in a crosshair layer: a 56px
          cell has no room to resolve a point, and min/high/now is the whole
          shape of an hour at one sample a minute. */}
      <title>{`${label} — last hour: now ${last}%, low ${min}%, high ${max}%`}</title>
      <path d={area} className={FILL[severity]} stroke="none" />
      <path
        d={line}
        className={STROKE[severity]}
        fill="none"
        strokeWidth={1.5}
        strokeLinejoin="round"
        strokeLinecap="round"
      />
    </svg>
  )
}
