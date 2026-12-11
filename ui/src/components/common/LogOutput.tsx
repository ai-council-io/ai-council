import { cn } from '@/lib/utils'

/**
 * `inherit` is for a log that already sits inside a tone-coloured panel (a
 * verdict banner, an alert box): it drops its own chrome and takes the
 * surrounding colour, so the box is not drawn twice.
 */
export type LogTone = 'warning' | 'danger' | 'muted' | 'inherit'

const toneClass: Record<LogTone, string> = {
  warning:
    'border-amber-600/20 bg-amber-500/[0.07] text-amber-900/90 dark:border-amber-400/20 dark:text-amber-200/90',
  danger: 'border-destructive/20 bg-destructive/[0.06] text-foreground/85',
  muted: 'border-border bg-muted/50 text-muted-foreground',
  inherit: 'border-0 bg-transparent p-0 text-current',
}

interface LogOutputProps {
  children: string
  tone?: LogTone
  /** Names the scroll region for screen readers. */
  label?: string
  className?: string
  'data-testid'?: string
}

/**
 * Renders machine-written text — tool logs, build output, stack traces, the
 * backend's `error_message` — inside a UI otherwise made of prose.
 *
 * It is a component and not a `<p>` because such text breaks paragraphs in two
 * ways. It carries unbreakable tokens (absolute paths, URLs with query strings)
 * that a paragraph pushes past the edge of its card and off the page, so lines
 * wrap `anywhere` here. And it has no length bound — a failed build can hand us
 * hundreds of lines — so the block caps its height and scrolls instead of
 * growing until the surrounding controls are pushed out of reach.
 *
 * Scrolling makes it a region a keyboard user must be able to reach, hence the
 * `tabIndex` and the name.
 */
export function LogOutput({
  children,
  tone = 'muted',
  label = 'Log output',
  className,
  ...rest
}: LogOutputProps) {
  return (
    <pre
      role="region"
      aria-label={label}
      tabIndex={0}
      className={cn(
        'max-h-64 overflow-y-auto rounded-sm border p-2.5',
        'font-mono text-xs leading-relaxed whitespace-pre-wrap wrap-anywhere',
        toneClass[tone],
        className,
      )}
      {...rest}
    >
      {children}
    </pre>
  )
}
