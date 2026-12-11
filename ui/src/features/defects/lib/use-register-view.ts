import { useMemo } from 'react'
import { componentFacets, filterRows, severityFacets, sortRows, tabCounts, tabOf } from './board'
import { vocabularyVerdict, type ComponentVocabulary, type VocabularyUnread } from './component-vocabulary'
import { ACTIVE, type DefectRow } from './defect-register'
import type { BoardView } from './use-board-filter'

/**
 * What the page draws from the register under the chosen view. Each facet takes its set from every row and its
 * counts from what the OTHER filters leave; the tabs count what every filter leaves; the list is the chosen tab of
 * that, in the chosen order. Whether the components are the project's own is judged over every row, as the counts
 * are.
 */
export function useRegisterView(
  rows: readonly DefectRow[],
  view: Pick<BoardView, 'severity' | 'component' | 'triage' | 'tab' | 'sort' | 'q'>,
  vocabulary: ComponentVocabulary | VocabularyUnread | undefined,
) {
  const { severity, component, triage, tab, sort, q } = view
  return useMemo(() => {
    const filtered = filterRows(rows, { severity, component, triage, q })
    const verdict = vocabularyVerdict(rows, vocabulary)
    return {
      severityFacets: severityFacets(rows, filterRows(rows, { severity: '', component, triage, q })),
      componentFacets: componentFacets(rows, filterRows(rows, { severity, component: '', triage, q })),
      /** Entries needing triage among what the other filters leave, whatever their status. */
      triageCount: filterRows(rows, { severity, component, triage: true, q }).length,
      tabs: tabCounts(filtered),
      /** Nothing at all passes the filters — not merely nothing in this tab. */
      noneMatch: filtered.length === 0,
      visible: sortRows(
        filtered.filter((r) => tabOf(r) === tab),
        sort,
      ),
      vocabulary: verdict,
      /** The components no architecture group or top directory names — marked where they are listed. */
      foreign: new Set(verdict.state === 'read' ? verdict.outside.map((o) => o.component) : []),
      /** The open and in-progress defects, over every row: what the fix-commit search asks about. */
      activeIds: [...new Set(rows.filter((r) => ACTIVE.includes(r.status as never)).map((r) => r.id))].sort(),
    }
  }, [rows, severity, component, triage, tab, sort, q, vocabulary])
}
