import { Info } from 'lucide-react'
import { languageLabel } from '@/features/quality/lib/source-display'
import { cn } from '@/lib/utils'
import type { CallCoverage } from '@/types/api'

interface CallCoverageNoticeProps {
  coverage: CallCoverage[] | undefined
  /** `strip` sits under a toolbar across the page; `inline` sits inside a panel. */
  variant?: 'strip' | 'inline'
}

const KIND: Record<CallCoverage['coverage'], { words: string; tone: string }> = {
  exact: { words: 'exact calls', tone: 'text-foreground' },
  heuristic: { words: 'calls matched by name', tone: 'text-foreground' },
  // Amber is how the product already says "this language is not covered" (Quality's
  // CoverageNotice): a language with no call edges must not read as a language that calls nothing.
  not_built: { words: 'calls not built', tone: 'text-amber-700 dark:text-amber-400' },
}

/**
 * The kind of call edge drawn as an edge: whole where the language names one target, dashed where
 * it is guessed by name, broken where no call edges are built at all.
 */
function EdgeMark({ coverage }: { coverage: CallCoverage['coverage'] }) {
  return (
    <svg viewBox="0 0 16 8" className="mt-[5px] h-2 w-4 shrink-0" aria-hidden="true">
      {coverage === 'not_built' ? (
        <>
          <line x1="1" y1="4" x2="5.5" y2="4" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
          <line x1="10.5" y1="4" x2="15" y2="4" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
        </>
      ) : (
        <line
          x1="1"
          y1="4"
          x2="15"
          y2="4"
          stroke="currentColor"
          strokeWidth="1.5"
          strokeLinecap="round"
          strokeDasharray={coverage === 'heuristic' ? '2.5 2' : undefined}
        />
      )}
    </svg>
  )
}

/** The server's sentence, without the language name it opens with — the row already names it. */
function sentence(item: CallCoverage): string {
  const prefix = `${item.language}: `
  const body = item.note.startsWith(prefix) ? item.note.slice(prefix.length) : item.note
  return body.charAt(0).toUpperCase() + body.slice(1)
}

/**
 * What a missing call edge means for each language on screen (ADR-158). Without it an empty
 * neighbourhood, or "No usages found", reads as "this code calls nothing" in a language whose
 * analysis builds no call edges at all. Renders nothing when the answer read no calls — the
 * package and module levels, or a target that is not code.
 */
export function CallCoverageNotice({ coverage, variant = 'strip' }: CallCoverageNoticeProps) {
  if (!coverage || coverage.length === 0) return null
  return (
    <div
      data-testid="call-coverage-notice"
      className={cn(
        'flex items-start gap-2 text-xs text-muted-foreground',
        variant === 'strip' ? 'border-b bg-muted/40 px-4 py-2' : 'rounded-md border bg-muted/30 px-2.5 py-2',
      )}
    >
      <Info className="mt-0.5 h-3.5 w-3.5 shrink-0" />
      <ul className="min-w-0 space-y-1">
        {coverage.map((item) => {
          const kind = KIND[item.coverage] ?? KIND.not_built
          return (
            <li key={item.language} data-coverage={item.coverage} className="flex items-start gap-1.5">
              <span className={cn('contents', kind.tone)}>
                <EdgeMark coverage={item.coverage} />
              </span>
              <p className="min-w-0">
                <span className={cn('font-medium', kind.tone)}>{languageLabel(item.language)}</span>
                {': '}
                <span className={kind.tone}>{kind.words}.</span> {sentence(item)}
              </p>
            </li>
          )
        })}
      </ul>
    </div>
  )
}
