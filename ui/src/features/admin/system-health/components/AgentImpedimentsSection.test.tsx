/**
 * The section must never let an unmeasured population read as a healthy one, and
 * must never let a model's sentence read as a machine's measurement.
 *
 * The whole feature exists because two states are indistinguishable from outside:
 * an unattended job that got what it needed, and one that was refused a tool and
 * returned a thinner answer that looks exactly like a good one. A panel that renders
 * "no impediments" the same way whether it examined 128 runs or none would reproduce
 * that same ambiguity at the last hop — which is the failure this page was built to
 * end, and the one `a-metric-that-cannot-be-computed-says-so` names.
 *
 * The second half is the same principle applied to the ACTIVE signal. A report is
 * free text an agent typed; an observation is what the runner watched happen. Both
 * belong on this page and neither may borrow the other's authority.
 */
import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { AgentImpedimentsSection } from './AgentImpedimentsSection'
import type {
  AgentImpediment,
  AgentImpedimentsReport,
} from '../api/use-agent-impediments'

const mockUse = vi.fn()
const mockDismissMutate = vi.fn()
const mockDismiss = vi.fn(() => ({
  mutate: mockDismissMutate,
  isPending: false,
  variables: undefined,
}))
// Only the transport is mocked. `isAgentReport` lives in its own module precisely so
// it is NOT — the component's split into reports and observations is the property
// these tests exist to check, and a stubbed predicate would decide it for them.
vi.mock('../api/use-agent-impediments', () => ({
  useAgentImpediments: () => mockUse(),
  useDismissImpediment: () => mockDismiss(),
}))

/** 8 Sep 2026, 10:00 UTC — a fixed instant so the rendered horizon is assertable. */
const SINCE_SECONDS = 1_757_325_600

/** A row the RUNNER produced: a tool asked for and denied, nobody speaking. */
function observation(over: Partial<AgentImpediment> = {}): AgentImpediment {
  return {
    job: 'ticket_distill',
    source_id: 'bind-1',
    subject: 'Ticket #10784: Sentry fork handling',
    refused_tools: ['WebFetch'],
    started_at_seconds: 1_757_000_000,
    reported_by: '',
    could_not: '',
    worked_around: '',
    would_unblock: '',
    report_id: '',
    ...over,
  }
}

/**
 * A row the AGENT produced: its own account, in its own words.
 *
 * `job` mirrors `reported_by` because the PRODUCER does: state-service builds a
 * report row with `job=report.reported_by` (repository.list_agent_impediments) —
 * a report has no journal job to name, so the reporter's own name fills that
 * column. The first version of this fixture invented `job: 'ticket_distill'`
 * instead, and that one invented field made the duplicate-name test unable to
 * fail: the pre-fix rendering printed two DIFFERENT strings against the fixture
 * and the SAME string in production. Measured — the mutation that restores the
 * pre-fix render was green until this line existed.
 */
function agentReport(over: Partial<AgentImpediment> = {}): AgentImpediment {
  return {
    ...observation({ refused_tools: [] }),
    job: 'ticket-distill for AF-345',
    reported_by: 'ticket-distill for AF-345',
    could_not: 'write knowledge on the branch I was told to use',
    worked_around: 'wrote a scratch file into the repository next door',
    would_unblock: 'let this job write knowledge on a non-default branch',
    report_id: 'rep-1',
    ...over,
  }
}

function report(over: Partial<AgentImpedimentsReport> = {}): AgentImpedimentsReport {
  return {
    impediments: [],
    runs_examined: 0,
    examined_since_seconds: SINCE_SECONDS,
    ...over,
  }
}

describe('AgentImpedimentsSection', () => {
  it('says nothing was examined rather than claiming health', () => {
    mockUse.mockReturnValue({ data: report({ runs_examined: 0 }), isError: false })
    render(<AgentImpedimentsSection />)

    expect(screen.getByText(/unmeasured/i)).toBeInTheDocument()
    // The load-bearing assertion: the clean sentence must be ABSENT, not merely
    // outranked. A panel that prints both leaves the reader to pick one.
    expect(screen.queryByText(/had the tools it reached for/i)).not.toBeInTheDocument()
  })

  it('reports health only when runs were actually examined', () => {
    mockUse.mockReturnValue({ data: report({ runs_examined: 128 }), isError: false })
    render(<AgentImpedimentsSection />)

    expect(screen.getByText(/had the tools it reached for/i)).toBeInTheDocument()
    expect(screen.queryByText(/unmeasured/i)).not.toBeInTheDocument()
  })

  /**
   * The clean state covers the measured half only. Saying so is not a caveat: the
   * active half has no denominator and never will, so its silence carries no
   * information — and a green panel that does not say that is read as "no agent had
   * a problem", which is the exact claim nothing here can support.
   */
  it('says the silence of the reporting half is not evidence', () => {
    mockUse.mockReturnValue({ data: report({ runs_examined: 128 }), isError: false })
    render(<AgentImpedimentsSection />)

    expect(screen.getByText(/silence,\s*not evidence/i)).toBeInTheDocument()
  })

  it('names the job, the subject and every refused tool', () => {
    mockUse.mockReturnValue({
      data: report({
        runs_examined: 42,
        impediments: [observation({ refused_tools: ['WebFetch', 'Bash'] })],
      }),
      isError: false,
    })
    render(<AgentImpedimentsSection />)

    expect(screen.getByText(/wanted a tool it does not have/i)).toBeInTheDocument()
    expect(screen.getByText('ticket_distill')).toBeInTheDocument()
    expect(screen.getByText(/Sentry fork handling/)).toBeInTheDocument()
    expect(screen.getByText('WebFetch')).toBeInTheDocument()
    expect(screen.getByText('Bash')).toBeInTheDocument()
  })

  /**
   * The two sentences no observation can ever carry. If these are dropped the panel
   * still shows a row, still shows a subject and a time, and still looks like it is
   * working — while the only part an operator can act on has gone.
   */
  it('quotes what an agent said it could not do, and what would have unblocked it', () => {
    mockUse.mockReturnValue({
      data: report({ runs_examined: 42, impediments: [agentReport()] }),
      isError: false,
    })
    render(<AgentImpedimentsSection />)

    expect(screen.getByText(/an agent said it could not do something/i)).toBeInTheDocument()
    expect(
      screen.getByText(/write knowledge on the branch I was told to use/),
    ).toBeInTheDocument()
    expect(
      screen.getByText(/wrote a scratch file into the repository next door/),
    ).toBeInTheDocument()
    expect(
      screen.getByText(/let this job write knowledge on a non-default branch/),
    ).toBeInTheDocument()
    expect(screen.getByText('ticket-distill for AF-345')).toBeInTheDocument()
  })

  /**
   * Measured in the browser: the row printed the reporter's name twice, once as
   * the job column and once as "said by". Two renderings of one fact make a
   * reader look for a difference between them.
   */
  it('names the reporter once, not twice', () => {
    mockUse.mockReturnValue({
      data: report({ runs_examined: 42, impediments: [agentReport()] }),
      isError: false,
    })
    render(<AgentImpedimentsSection />)

    expect(
      screen.getAllByText(/ticket-distill for AF-345/i),
    ).toHaveLength(1)
  })

  /**
   * The three sentences must stay THREE, each under its own label.
   *
   * Not a style point, and not covered by the assertions above: they match a
   * substring, so a render that joined the sentences into one paragraph would
   * satisfy every one of them. A neighbouring panel on this page shipped exactly
   * that defect — three notes through `notes.join(' ')` put a count next to a
   * denominator it did not belong to, and a reader took the adjacency for a
   * relation. Here the cost would be worse: "did instead" reading as part of
   * "could not" turns a workaround into a complaint.
   *
   * So this asserts the BOUNDARY — an element whose whole text is one sentence —
   * which no joined render can produce.
   */
  it('keeps the three sentences apart, each under its own label', () => {
    const item = agentReport()
    mockUse.mockReturnValue({
      data: report({ runs_examined: 42, impediments: [item] }),
      isError: false,
    })
    render(<AgentImpedimentsSection />)

    for (const [label, sentence] of [
      ['could not', item.could_not],
      ['did instead', item.worked_around],
      ['would have unblocked it', item.would_unblock],
    ] as const) {
      // `selector: 'dt'` because the intro paragraph above the rows quotes one of
      // these labels in an <em> — the collision is the panel working as intended
      // (it tells the operator which sentence to act on), so the query narrows
      // rather than the prose changing.
      const term = screen.getByText(label, { selector: 'dt' })
      const value = term.nextElementSibling
      expect(value?.textContent).toBe(sentence)
    }
  })

  /**
   * A report is a CLAIM. Presented beside a measurement with no marking, it borrows
   * the measurement's authority — and the name in `reported_by` is itself something
   * the model typed.
   */
  it('marks an agents own words as unverified', () => {
    mockUse.mockReturnValue({
      data: report({ runs_examined: 42, impediments: [agentReport()] }),
      isError: false,
    })
    render(<AgentImpedimentsSection />)

    expect(screen.getByText(/unverified/i)).toBeInTheDocument()
  })

  /**
   * The ordering trap. A report carries no `runs_examined` — it is written by an
   * agent's call, not found by a journal sweep — so deciding `unmeasured` on the
   * denominator FIRST hides every report on a deployment whose journals are empty.
   * That is the deployment most likely to have them, and the panel would show
   * "nothing to read" over a page of complaints.
   */
  it('shows a report even when no host-job run was examined', () => {
    mockUse.mockReturnValue({
      data: report({ runs_examined: 0, impediments: [agentReport()] }),
      isError: false,
    })
    render(<AgentImpedimentsSection />)

    expect(screen.getByText(/an agent said it could not do something/i)).toBeInTheDocument()
    expect(screen.queryByText(/no host-job run to read/i)).not.toBeInTheDocument()
  })

  /** The control for the row above: an observation must not be dressed as a report. */
  it('keeps an observation out of the reported section', () => {
    mockUse.mockReturnValue({
      data: report({ runs_examined: 42, impediments: [observation()] }),
      isError: false,
    })
    render(<AgentImpedimentsSection />)

    expect(screen.getByText(/wanted a tool it does not have/i)).toBeInTheDocument()
    expect(
      screen.queryByText(/an agent said it could not do something/i),
    ).not.toBeInTheDocument()
  })

  /**
   * The counter has no denominator and cannot be given one — nothing knows how many
   * agents hit a wall and said nothing. Printing a bare number beside "runs examined
   * 128" invites it to be read as 0 of 128, which is a rate over a population that
   * does not exist.
   */
  it('says the reported counter has no denominator', () => {
    mockUse.mockReturnValue({ data: report({ runs_examined: 128 }), isError: false })
    render(<AgentImpedimentsSection />)

    expect(screen.getByText(/no denominator/i)).toBeInTheDocument()
  })

  /**
   * The operator's half of the loop. Without it the page only grows, and a page
   * that can never be cleared stops being read — at which point the reports are
   * being collected for nobody.
   */
  it('offers to dismiss a report, and hands back its id', () => {
    mockUse.mockReturnValue({
      data: report({
        runs_examined: 42,
        impediments: [agentReport({ report_id: 'rep-77' })],
      }),
      isError: false,
    })
    render(<AgentImpedimentsSection />)

    fireEvent.click(screen.getByRole('button', { name: /dismiss/i }))

    expect(mockDismissMutate).toHaveBeenCalledWith('rep-77')
  })

  /**
   * The control, and it is not symmetry for its own sake: an observation is
   * recomputed from an ingest journal on every read, so dismissing one would
   * appear to work and the row would come straight back.
   */
  it('offers no dismissal on a row nobody wrote', () => {
    mockUse.mockReturnValue({
      data: report({ runs_examined: 42, impediments: [observation()] }),
      isError: false,
    })
    render(<AgentImpedimentsSection />)

    expect(screen.queryByRole('button', { name: /dismiss/i })).not.toBeInTheDocument()
  })

  it('an unreadable section says so instead of showing an empty clean state', () => {
    mockUse.mockReturnValue({ data: undefined, isError: true })
    render(<AgentImpedimentsSection />)

    expect(screen.getByText(/could not be read/i)).toBeInTheDocument()
    expect(screen.queryByText(/nothing refused/i)).not.toBeInTheDocument()
  })

  it('renders a run with no timestamp as absent, never as 1970', () => {
    mockUse.mockReturnValue({
      data: report({
        runs_examined: 3,
        impediments: [
          observation({
            job: 'document_ingest',
            source_id: 'src-9',
            subject: 'spec.md',
            refused_tools: ['Bash'],
            started_at_seconds: 0,
          }),
        ],
      }),
      isError: false,
    })
    render(<AgentImpedimentsSection />)

    expect(screen.getByText('—')).toBeInTheDocument()
    expect(screen.queryByText(/1970/)).not.toBeInTheDocument()
  })

  /**
   * The horizon is a fact about the LISTING, and every assertion above is written
   * over rows or over the counter — none of them can see it go missing.
   *
   * Without it "Across 104 runs, no agent asked for a capability its job does not
   * grant" reads as a statement about the whole life of the install, while the runs
   * that predate the measurement are precisely the ones nobody looked at. The
   * denominator was made honest cell by cell; this is the same honesty at the level
   * of the population.
   */
  it('says how far back the examined runs go, not just how many', () => {
    mockUse.mockReturnValue({
      data: report({ runs_examined: 104, examined_since_seconds: SINCE_SECONDS }),
      isError: false,
    })
    render(<AgentImpedimentsSection />)

    const expected = new Date(SINCE_SECONDS * 1000).toLocaleDateString()
    // Once in the counter rail, once inside the sentence that makes the claim.
    expect(screen.getAllByText(new RegExp(expected.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')))).not.toHaveLength(0)
  })

  it('an examined population with no horizon says so instead of claiming 1970', () => {
    mockUse.mockReturnValue({
      data: report({ runs_examined: 12, examined_since_seconds: 0 }),
      isError: false,
    })
    render(<AgentImpedimentsSection />)

    expect(screen.getByText(/had the tools it reached for/i)).toBeInTheDocument()
    expect(screen.queryByText(/1970/)).not.toBeInTheDocument()
  })
})
