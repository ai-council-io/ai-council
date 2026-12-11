import type { TreePathResponse } from '@/types/api'

/**
 * What the Code tree must open to show the selected entity (ADR-161): every level on its path,
 * and how many rows of each level must be loaded for the next step to be among them. Kept out of
 * TreeNodeItem.tsx so that file exports only components (Fast Refresh).
 */
export interface TreeReveal {
  ancestors: ReadonlySet<string>
  minRows: ReadonlyMap<string, number>
}

export const NOTHING_TO_REVEAL: TreeReveal = { ancestors: new Set(), minRows: new Map() }

/** Read a path answer into what to open: each step's level is opened and read past its `index`. */
export function revealFromPath(path: TreePathResponse | undefined): TreeReveal {
  if (!path || path.steps.length === 0) return NOTHING_TO_REVEAL
  return {
    ancestors: new Set(path.steps.map((step) => step.parent_fqn).filter(Boolean)),
    minRows: new Map(path.steps.map((step) => [step.parent_fqn, step.index + 1])),
  }
}
