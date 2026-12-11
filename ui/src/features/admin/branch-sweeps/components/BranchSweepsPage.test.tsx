import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import type { BranchSweepRun, BranchSweepsResponse } from '../api/use-branch-sweeps'

// The page is the last hop of AF-340, so these assertions are about what a person READS,
// not about which fields arrived. Three of them exist because the wrong answer is
// plausible: an empty page that reads as health, a project with no repositories filed as a
// failure, and a rebuild count that hides how many rebuilds did not happen.

const calls: { onlyFailed: boolean; limit: number; offset: number }[] = []
let response: BranchSweepsResponse = {
  items: [], total: 0, examined: 0, unscoped: false,
}

vi.mock('../api/use-branch-sweeps', async () => {
  const actual = await vi.importActual<
    typeof import('../api/use-branch-sweeps')
  >('../api/use-branch-sweeps')
  return {
    ...actual,
    useBranchSweeps: (q: { onlyFailed: boolean; limit: number; offset: number }) => {
      calls.push(q)
      return { data: response, isLoading: false, isError: false }
    },
  }
})

const { default: BranchSweepsPage } = await import('./BranchSweepsPage')

function run(over: Partial<BranchSweepRun> = {}): BranchSweepRun {
  return {
    id: 'run-1',
    project_id: 'p-1',
    project_name: 'council',
    trigger: 'sweep',
    repos_synced: 1,
    branches_upserted: 4,
    edges_written: 4,
    marked_deleted: 0,
    overlays_ordered: 3,
    overlays_rebuilt: 2,
    overlays_deferred: 1,
    overlays_dormant: 0,
    overlays_inactive: 0,
    branches_pending: 0,
    converged: true,
    nothing_to_sweep: false,
    // A pass that measured its repairs and had none — the ordinary row since migration 067.
    anchors_readmitted: 0,
    anchors_undecided: 0,
    deletions_deferred: 0,
    content_merges_unchecked: 0,
    refused: [],
    errors: [],
    started_at: '2026-08-27T06:00:00Z',
    finished_at: '2026-08-27T06:00:30Z',
    ...over,
  }
}

beforeEach(() => {
  calls.length = 0
  response = { items: [], total: 0, examined: 0, unscoped: false }
})

describe('BranchSweepsPage', () => {
  it('prints the denominator beside the count', () => {
    response = { items: [run()], total: 1, examined: 3552, unscoped: false }
    render(<BranchSweepsPage />)
    expect(screen.getByTestId('ledger-examined')).toHaveTextContent('3552')
    expect(screen.getByTestId('ledger-total')).toHaveTextContent('1')
  })

  it('an install nobody has swept says so, and refuses to read as health', () => {
    response = { items: [], total: 0, examined: 0, unscoped: false }
    render(<BranchSweepsPage />)
    const empty = screen.getByTestId('sweeps-empty')
    expect(empty).toHaveTextContent(/No sweep has been recorded yet/i)
    expect(empty).toHaveTextContent(/not a clean bill of health/i)
  })

  it('an install with nothing failing names the number it examined (control)', () => {
    // The control for the case above: same empty list, and the two must not read alike.
    response = { items: [], total: 0, examined: 3552, unscoped: false }
    render(<BranchSweepsPage />)
    fireEvent.click(screen.getByRole('button', { name: /failing only/i }))
    const empty = screen.getByTestId('sweeps-empty')
    expect(empty).toHaveTextContent(/No failing passes in the 3552 recorded/i)
    expect(empty).not.toHaveTextContent(/No sweep has been recorded/i)
  })

  it('a project with no repositories is not filed as a failure', () => {
    response = {
      items: [run({ nothing_to_sweep: true, branches_upserted: 0 })],
      total: 1,
      examined: 1,
      unscoped: false,
    }
    render(<BranchSweepsPage />)
    expect(screen.getByText(/nothing to sweep/i)).toBeInTheDocument()
    expect(screen.queryByText(/\d+ errors?/i)).not.toBeInTheDocument()
  })

  it('shows the rebuild GAP, not just the rebuilds', () => {
    response = { items: [run()], total: 1, examined: 1, unscoped: false }
    render(<BranchSweepsPage />)
    // `2` alone would let a pass that ordered 3 and finished 2 read as a small clean one.
    expect(screen.getByText(/2 of 3/)).toBeInTheDocument()
    expect(screen.getByText(/1 next pass/)).toBeInTheDocument()
  })

  it('says why a stale line was not queued, so "0 of 0" does not read as nothing to do', () => {
    // The live shape of odoo/northwind's first pass on the new queue rules (2026-09-17 13:00Z):
    // nothing ordered, nothing deferred — and 30 stale branches left out because they were
    // merged or never pushed. Without the count the row is indistinguishable from a project
    // whose overlays are all current.
    response = {
      items: [run({ overlays_ordered: 0, overlays_rebuilt: 0, overlays_deferred: 0, overlays_inactive: 30 })],
      total: 1, examined: 1, unscoped: false,
    }
    render(<BranchSweepsPage />)
    expect(screen.getByText(/0 of 0/)).toBeInTheDocument()
    expect(screen.getByText(/30 not queued: merged or never pushed/)).toBeInTheDocument()
  })

  it('prints no "not queued" note when nothing was left out (control)', () => {
    response = { items: [run()], total: 1, examined: 1, unscoped: false }
    render(<BranchSweepsPage />)
    expect(screen.queryByText(/not queued/)).not.toBeInTheDocument()
  })

  it('names every error line rather than counting them silently', () => {
    response = {
      items: [
        run({
          errors: ['repo git_test: connection refused', 'overlay PROJ-1: export failed'],
          refused: ['repo web: the graph refused an empty report'],
        }),
      ],
      total: 1,
      examined: 1,
      unscoped: false,
    }
    render(<BranchSweepsPage />)
    // Two errors and one refusal, named separately. `3 errors` — what this asserted
    // until 2026-08-27 — reconciles with neither of the three lines below the row, and
    // re-collapsed the split AF-255 made through seven layers.
    expect(screen.getByText(/2 errors/i)).toBeInTheDocument()
    expect(screen.getByText(/1 refused/i)).toBeInTheDocument()
    expect(screen.getByText(/connection refused/)).toBeInTheDocument()
    expect(screen.getByText(/export failed/)).toBeInTheDocument()
    expect(screen.getByText(/the graph refused an empty report/)).toBeInTheDocument()
  })

  it('a refusal alone is a failure, the same rule the server filters by', () => {
    // The pair for tests/integration/test_state_postgres.py::test_a_refusal_counts_as_a_failure.
    // Both sides answer "did this pass fail" and must answer it the same way: measured live
    // 2026-08-27, the screen said "1 error" for a refusal-only pass while the server's
    // failing-only filter dropped it.
    //
    // This assertion USED to demand that same "1 error" — the defect written down as the
    // specification. The pass is failing either way; what it must not do is call the
    // refusal something it is not.
    response = {
      items: [
        run({
          errors: [],
          refused: ['serena: empty branch report while the graph knows 154 branches'],
        }),
      ],
      total: 1,
      examined: 1,
      unscoped: false,
    }
    render(<BranchSweepsPage />)
    expect(screen.getByText(/1 refused/i)).toBeInTheDocument()
    expect(screen.getByText(/refusing|empty branch report/i)).toBeInTheDocument()
    expect(screen.queryByText(/nothing to sweep/i)).not.toBeInTheDocument()
  })

  it('the failing-only toggle asks the server, and resets the page', () => {
    response = { items: [run()], total: 120, examined: 120, unscoped: false }
    render(<BranchSweepsPage />)
    fireEvent.click(screen.getByRole('button', { name: /older/i }))
    fireEvent.click(screen.getByRole('button', { name: /failing only/i }))
    const last = calls[calls.length - 1]
    expect(last.onlyFailed).toBe(true)
    // Paging into a filter with fewer rows would otherwise land on an empty window that
    // reads as "nothing failing".
    expect(last.offset).toBe(0)
  })

  it('no active company says the journal was not read, not that it is empty', () => {
    response = { items: [], total: 0, examined: 0, unscoped: true }
    render(<BranchSweepsPage />)
    expect(screen.getByText(/No company is active/i)).toBeInTheDocument()
    expect(screen.queryByTestId('sweeps-empty')).not.toBeInTheDocument()
  })
})

describe('a refusal is not an error, and the badge must not say it is', () => {
  beforeEach(() => {
    calls.length = 0
  })

  // AF-255 split `refused` from `errors` through seven layers precisely because they are
  // different facts: a refusal is a state the caller can fix ("I could not read this
  // repository"), an error is a fault. This badge folded them back into one word at the
  // last hop — measured live 2026-08-27, where 155 rows carrying `errors: 0, refused: 1`
  // all printed "1 ERROR".
  //
  // The rail stays red for both: a refused pass IS a failing pass, which is the whole
  // point of the `errors OR refused` predicate. Only the word changes.

  it('a refusal alone is named a refusal', () => {
    response = {
      items: [run({ errors: [], refused: ['serena: could not read the repository'] })],
      total: 1, examined: 1, unscoped: false,
    }

    render(<BranchSweepsPage />)

    expect(screen.getByText(/1 refused/i)).toBeInTheDocument()
    expect(screen.queryByText(/\berrors?\b/i)).not.toBeInTheDocument()
  })

  it('an error alone is still named an error (control)', () => {
    // Without this the fix could rename everything to "refused" and the first test
    // would still pass — the pair is what pins the distinction rather than the label.
    response = {
      items: [run({ errors: ['devenv: Connect call failed'], refused: [] })],
      total: 1, examined: 1, unscoped: false,
    }

    render(<BranchSweepsPage />)

    expect(screen.getByText(/1 error/i)).toBeInTheDocument()
    expect(screen.queryByText(/refused/i)).not.toBeInTheDocument()
  })

  it('a pass carrying both says both, and never sums them into one word', () => {
    response = {
      items: [run({
        errors: ['a', 'b'],
        refused: ['c'],
      })],
      total: 1, examined: 1, unscoped: false,
    }

    render(<BranchSweepsPage />)

    // The old badge printed "3 errors" here — a number nobody could reconcile with the
    // two lines rendered beneath the row.
    expect(screen.getByText(/2 errors/i)).toBeInTheDocument()
    expect(screen.getByText(/1 refused/i)).toBeInTheDocument()
  })
})

describe('a pass that could not finish', () => {
  it('says how many branches are left, in amber rather than red', () => {
    // A repository too large for one pass leaves its remaining branches here and writes
    // nothing that pass. Red would send an operator looking for a fault that is not there —
    // which is what three weeks of identical hourly errors already cost (ADR-107).
    response = {
      items: [run({ branches_pending: 412, converged: false })],
      total: 1, examined: 1, unscoped: false,
    }
    render(<BranchSweepsPage />)
    const line = screen.getByText(/412 branches left for the next pass/)
    expect(line).toBeInTheDocument()
    expect(line.className).toContain('amber')
  })

  it('says nothing when the pass converged (control)', () => {
    response = {
      items: [run({ branches_pending: 0, converged: true })],
      total: 1, examined: 1, unscoped: false,
    }
    render(<BranchSweepsPage />)
    expect(screen.queryByText(/left for the next pass/)).toBeNull()
  })
})

describe('what a pass repaired (ADR-167, ADR-168)', () => {
  it('names each repair under the branch counts', () => {
    response = {
      items: [run({
        anchors_readmitted: 20, anchors_undecided: 2, deletions_deferred: 138,
        content_merges_unchecked: 4,
      })],
      total: 1, examined: 1, unscoped: false,
    }
    render(<BranchSweepsPage />)
    expect(screen.getByText('20 hidden knowledge anchors restored')).toBeInTheDocument()
    expect(screen.getByText('2 knowledge anchors still hidden')).toBeInTheDocument()
    expect(screen.getByText('138 branches not marked gone')).toBeInTheDocument()
    expect(screen.getByText('4 merge checks left for the next pass')).toBeInTheDocument()
    expect(screen.queryByText('repairs not measured')).not.toBeInTheDocument()
  })

  it('says a pass that measured nothing was not measured — never a clean row', () => {
    response = {
      items: [run({
        id: 'old', anchors_readmitted: null, anchors_undecided: null,
        deletions_deferred: null, content_merges_unchecked: null,
      })],
      total: 1, examined: 1, unscoped: false,
    }
    render(<BranchSweepsPage />)
    expect(screen.getByText('repairs not measured')).toBeInTheDocument()
  })

  it('prints nothing for a measured zero (control)', () => {
    response = { items: [run()], total: 1, examined: 1, unscoped: false }
    render(<BranchSweepsPage />)
    expect(screen.queryByText('repairs not measured')).not.toBeInTheDocument()
    expect(screen.queryByText(/anchor|not marked gone|merge check/)).not.toBeInTheDocument()
  })

  it('a project with nothing to sweep has nothing to repair, measured or not', () => {
    response = {
      items: [run({
        nothing_to_sweep: true, anchors_readmitted: null, anchors_undecided: null,
        deletions_deferred: null, content_merges_unchecked: null,
      })],
      total: 1, examined: 1, unscoped: false,
    }
    render(<BranchSweepsPage />)
    expect(screen.queryByText('repairs not measured')).not.toBeInTheDocument()
  })
})
