import { GitBranch } from 'lucide-react'
import { useBranches } from '@/features/branches/api/use-branches'

interface BranchPickerProps {
  projectId: string | undefined
  value: string
  onChange: (branch: string) => void
  /** What choosing a branch does, read out by a screen reader beside the select. */
  purpose: string
}

/**
 * Which branch a page is read from — Knowledge (ADR-061 §13) and Quality's issues
 * (ADR-162), each saying in `purpose` what the choice changes.
 *
 * A NAME, never a repository: the server binds a name with no repository to every
 * repository that has a branch by that name (`_feed_scopes`, and the knowledge
 * road's rule before it), because two repositories of one project routinely both
 * call it `main`.
 *
 * The empty option is labelled "Default branch", not "All branches" — that is
 * what the server actually serves a reader who names none, and calling it "all"
 * would be a lie the moment branch-scoped reads are switched on. A control that
 * describes the wrong thing is worse than no control.
 *
 * Deleted branches are left out here, unlike on the Branches screen: this is a
 * picker for reading, and a branch whose knowledge is archived is not somewhere
 * you can read from.
 *
 * ## The width bound is load-bearing, not styling
 *
 * A native <select> takes its intrinsic width from its WIDEST OPTION, so an
 * unbounded one hands the header's layout to a remote list named by whoever cut
 * the branches. Measured 2026-09-08 against the live stand, project 005945cd
 * (155 branches, longest `jetbrains-junie-issue-473-run-d663a82b-...`): the
 * select rendered 442px wide, the header's action group grew from 835px to
 * 1305px, and the page's primary action — "Create" — was drawn at [1624, 1713]
 * inside a [224, 1600] clipping box. Present in the DOM, correct in every unit
 * test, and unreachable by a person.
 *
 * `max-w` caps the intrinsic width; `min-w-0` lets it shrink below that when the
 * row is tight; `truncate` is what keeps a clipped name legible as a clipped
 * name. Held by ui/e2e/knowledge-search.spec.ts, whose control REBUILDS the
 * pre-2026-09-08 select beside the real one — same options, old className,
 * measured off-screen — because stripping the bound in place proves nothing:
 * `min-w-0` lets flexbox shrink the select anyway, and the overflow probe only
 * sees elements lying WHOLLY outside their clipping box.
 */
export function BranchPicker({ projectId, value, onChange, purpose }: BranchPickerProps) {
  const { data } = useBranches(projectId)
  const branches = (data?.branches ?? []).filter((b) => b.status !== 'deleted')

  if (branches.length === 0) return null

  const names = [...new Set(branches.map((b) => b.name))].sort((a, b) => a.localeCompare(b))

  return (
    <label className="flex min-w-0 items-center gap-1.5 text-xs text-muted-foreground">
      <GitBranch className="h-3.5 w-3.5 shrink-0" />
      <span className="sr-only">{purpose}</span>
      <select
        data-testid="branch-picker"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="h-8 min-w-0 max-w-[12rem] truncate rounded-md border bg-background px-2 text-xs text-foreground"
      >
        <option value="">Default branch</option>
        {names.map((name) => (
          <option key={name} value={name}>
            {name}
          </option>
        ))}
      </select>
    </label>
  )
}
