import type { BranchItem } from '../api/use-branches'

/** Branches sharing one parent. `parent` is empty for the roots. */
export interface BranchGroup {
  parent: string
  branches: BranchItem[]
}

export interface RepoGroup {
  repoId: string
  groups: BranchGroup[]
  total: number
}

/**
 * Group branches by the branch they were cut from.
 *
 * The data is a forest, not a list: every branch points at a parent and the
 * default branch is the root. A flat table would drop the one relationship this
 * whole feature exists to record — and the shape is the answer to the question
 * the screen is for. A project whose 44 branches all hang off `stable` looks
 * different at a glance from one with three long stacks.
 *
 * Every branch lands in exactly one group, so nothing can go missing: a root is
 * not a header, it is a row in the "no parent" group. Groups are ordered by size
 * so the trunk comes first, then by name so two reads of an unchanged project
 * never disagree.
 */
export function groupByParent(branches: BranchItem[]): BranchGroup[] {
  const byParent = new Map<string, BranchItem[]>()
  for (const branch of branches) {
    const siblings = byParent.get(branch.parent)
    if (siblings) siblings.push(branch)
    else byParent.set(branch.parent, [branch])
  }

  return [...byParent.entries()]
    .map(([parent, items]) => ({
      parent,
      branches: [...items].sort((a, b) => a.name.localeCompare(b.name)),
    }))
    .sort((a, b) => {
      // Roots first — they are the trunk everything else hangs off.
      if (!a.parent !== !b.parent) return a.parent ? 1 : -1
      if (a.branches.length !== b.branches.length) {
        return b.branches.length - a.branches.length
      }
      return a.parent.localeCompare(b.parent)
    })
}

/**
 * Split by repository, then by parent.
 *
 * Two repositories of one project routinely have a branch of the same name
 * (ADR-046), so merging them would silently show one picture for two different
 * things. Repositories are ordered by the caller-supplied list so the screen
 * matches the project's own ordering; anything unknown falls to the end.
 */
export function groupByRepository(
  branches: BranchItem[],
  repoOrder: string[],
): RepoGroup[] {
  const byRepo = new Map<string, BranchItem[]>()
  for (const branch of branches) {
    const kin = byRepo.get(branch.repo_id)
    if (kin) kin.push(branch)
    else byRepo.set(branch.repo_id, [branch])
  }

  const rank = (id: string) => {
    const at = repoOrder.indexOf(id)
    return at === -1 ? repoOrder.length : at
  }

  return [...byRepo.entries()]
    .sort(([a], [b]) => rank(a) - rank(b) || a.localeCompare(b))
    .map(([repoId, items]) => ({
      repoId,
      groups: groupByParent(items),
      total: items.length,
    }))
}
