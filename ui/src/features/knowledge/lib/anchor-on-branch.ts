import type { PatternBinding } from '@/types/api'

/**
 * An anchor that matches nothing in the BASE graph but does match on a branch.
 *
 * graph-service records `on_branches` beside a `no_match` verdict when the file exists only in a
 * branch's overlay (`graph_service/domain/knowledge.py::_branches_carrying`). The verdict stays
 * true — knowledge binds to the base graph alone — but the repair is the opposite of a typo's:
 * there is nothing to fix in the pattern. On production (2026-09-22) three such anchors were shown
 * the typo advice and their author was sent to correct patterns that were right.
 *
 * Rendered by the entry's own panel, with the same meaning the MCP write receipt gives it
 * (`fmt_dead_anchors`, group `only_on_branch`). It is not a repair: graph-service does not count
 * it dead (`PatternBinding.is_dead`).
 */
export function branchesOf(binding: Pick<PatternBinding, 'verdict' | 'on_branches'>): string[] {
  if (binding.verdict !== 'no_match') return []
  return (binding.on_branches ?? []).filter((b) => b.length > 0)
}

export const ON_BRANCH_SHORT = 'on a branch only'

export function onBranchReason(branches: string[]): string {
  return (
    `Matches nothing in the base graph, but exists on ${branches.join(', ')}. Knowledge binds ` +
    'to the base graph only, so this anchor starts delivering once that branch is merged and ' +
    'the base is analysed again — there is nothing to fix in the pattern.'
  )
}
