import { useId } from 'react'
import { AlertTriangle, CheckCircle2, SlidersHorizontal } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'
import type { DefectRegister } from '../lib/defect-register'
import { defaultSort, type SeverityFacet } from '../lib/board'
import type { FixCommitsVerdict } from '../lib/fix-commits'
import type { BoardView } from '../lib/use-board-filter'
import type { Fold } from '../lib/use-fold'
import type { useRegisterView } from '../lib/use-register-view'
import { ComponentVocabularyLine } from './ComponentVocabularyLine'
import { OrderSelect, TriageToggle } from './DefectList'
import { FixCommitsLine } from './FixCommitsLine'
import { WhereDefectsAre } from './WhereDefectsAre'
import { defectSeverityAccent, severityWord } from '../lib/severity-look'

/**
 * The answer to "how many defects are open" — and, on the same line, whether that answer is whole and which commits
 * say they fix an open defect (DF-7.5). The count is only as true as the number of defects in no status count is
 * close to zero (ADR-234, decision 10), so that is said on every visit, zero included. Under it, the open defects by
 * severity, and where they are (DF-8.3) with whether those components are the project's own (DF-7.3).
 *
 * Below `sm` the facets — severity, where, needs triage, the order — fold behind one "Filters" control that counts
 * those narrowing the list, so the list has room on a short phone. One element cannot stand in two parents, so the
 * width is read in JS (`useMediaQuery`, as the Knowledge page does) for the two controls that move.
 */
interface RegisterSummaryProps {
  register: DefectRegister
  /** What the page draws under the chosen view: the facets, the foreign components, the vocabulary. */
  shown: ReturnType<typeof useRegisterView>
  /** Which commits on the page's branch say they fix an open defect (DF-7.5). */
  fixes: FixCommitsVerdict
  /** The severity and component filters live here; the bar and the strip set them. */
  view: BoardView
  fold: Fold
}


export function RegisterSummary(props: Readonly<RegisterSummaryProps>) {
  const { register, fixes, view, fold } = props
  const open = register.byStatus.open + register.byStatus['in-progress']
  const facetsId = useId()
  return (
    <section aria-label="Open defects" className="space-y-3">
      <div className="flex flex-wrap items-center gap-x-5 gap-y-1.5">
        <p className="mr-auto text-lg leading-none sm:mr-0">
          <span className="text-3xl font-semibold tabular-nums" data-testid="defects-open-count">{open}</span>{' '}
          open
          {register.byStatus['in-progress'] > 0 && (
            <span className="text-muted-foreground">, {register.byStatus['in-progress']} in progress</span>
          )}
        </p>
        {!fold.wide && <FiltersToggle open={fold.open} onToggle={fold.toggle} controls={facetsId} count={narrowing(view)} />}
        <Wholeness withoutStatus={register.withoutStatus} />
        <FixCommitsLine verdict={fixes} />
      </div>
      <div id={facetsId} className={cn('flex-col gap-3', fold.wide || fold.open ? 'flex' : 'hidden')}>
        <Facets {...props} />
      </div>
    </section>
  )
}

function Facets({ shown, view, fold }: Readonly<RegisterSummaryProps>) {
  return (
    <>
      <SeverityBar facets={shown.severityFacets} severity={view.severity} onSeverity={(s) => view.set('severity', s)} />
      <div className="space-y-1.5">
        <WhereDefectsAre
          facets={shown.componentFacets}
          foreign={shown.foreign}
          component={view.component}
          onComponent={(c) => view.set('component', c)}
        />
        <ComponentVocabularyLine verdict={shown.vocabulary} />
      </div>
      {!fold.wide && (
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <TriageToggle view={view} count={shown.triageCount} />
          <OrderSelect view={view} />
        </div>
      )}
    </>
  )
}

/** How many of the folded controls narrow or reorder the list now: the count "Filters" shows while folded. */
function narrowing(view: BoardView): number {
  return [view.severity, view.component, view.triage, view.sort !== defaultSort(view.tab)].filter(Boolean).length
}

/** Below `sm` only: opens the folded facets, and says how many of them are set. */
function FiltersToggle({ open, onToggle, controls, count }: Readonly<{ open: boolean; onToggle: () => void; controls: string; count: number }>) {
  return (
    <Button
      type="button"
      variant={open ? 'secondary' : 'outline'}
      size="sm"
      className="h-8 shrink-0 gap-1.5"
      aria-expanded={open}
      aria-controls={controls}
      onClick={onToggle}
    >
      <SlidersHorizontal className="h-3.5 w-3.5" />
      Filters
      {count > 0 && (
        <Badge variant="secondary" className="h-5 min-w-5 justify-center px-1 text-xs tabular-nums">
          {count}
          <span className="sr-only"> active</span>
        </Badge>
      )}
    </Button>
  )
}

function Wholeness({ withoutStatus }: Readonly<{ withoutStatus: number }>) {
  if (withoutStatus === 0) {
    return (
      <p className="flex items-center gap-1.5 text-sm text-muted-foreground" data-testid="defects-without-status">
        <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" />
        One status each, so this count is whole.
      </p>
    )
  }
  return (
    <p
      className="flex basis-full items-start gap-1.5 text-sm text-amber-700 dark:text-amber-400"
      data-testid="defects-without-status"
    >
      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
      <span>
        {withoutStatus} {withoutStatus === 1 ? 'entry tagged defect has' : 'entries tagged defect have'} no status
        or several, so {withoutStatus === 1 ? 'it is' : 'they are'} in no count here — there may be more open
        defects than this. They are listed under “Without a status”.
      </span>
    </p>
  )
}

/**
 * Open defects by severity, as one proportional bar whose legend is the filter: press a severity
 * to see only it, press it again to see all. A severity with none open stays on screen at 0.
 */
function SeverityBar({
  facets,
  severity,
  onSeverity,
}: Readonly<{ facets: SeverityFacet[]; severity: string; onSeverity: (s: string) => void }>) {
  const total = facets.reduce((n, f) => n + f.count, 0)
  return (
    <div className="space-y-2">
      <div className="flex h-2 overflow-hidden rounded-full bg-muted" aria-hidden="true">
        {facets.map((f) =>
          f.count > 0 ? (
            <div
              key={f.severity}
              className={defectSeverityAccent(f.severity).dot}
              style={{ width: `${(f.count / total) * 100}%` }}
            />
          ) : null,
        )}
      </div>
      <div className="-mx-1 flex gap-2 overflow-x-auto px-1 pb-1 sm:flex-wrap sm:overflow-visible" role="group" aria-label="Filter by severity">
        {facets.map((f) => (
          <SeverityChip key={f.severity} facet={f} active={severity === f.severity} onPress={onSeverity} />
        ))}
      </div>
    </div>
  )
}

function SeverityChip({
  facet,
  active,
  onPress,
}: Readonly<{ facet: SeverityFacet; active: boolean; onPress: (s: string) => void }>) {
  const accent = defectSeverityAccent(facet.severity)
  return (
    <button
      type="button"
      aria-pressed={active}
      onClick={() => onPress(active ? '' : facet.severity)}
      className={cn(
        'flex shrink-0 items-center gap-2 rounded-md border px-2.5 py-1.5 text-sm transition-colors',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
        active ? accent.selected : 'bg-card/40 hover:bg-muted/50',
      )}
    >
      <span className={cn('h-2 w-2 shrink-0 rounded-full', accent.dot)} />
      <span className="capitalize">{severityWord(facet.severity)}</span>
      <span className={cn('font-semibold tabular-nums', accent.text)}>{facet.count}</span>
    </button>
  )
}
