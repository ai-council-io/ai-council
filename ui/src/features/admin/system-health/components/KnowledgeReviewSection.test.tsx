import { MemoryRouter } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, within } from '@testing-library/react'

import type {
  KnowledgeReviewCalibration,
  KnowledgeReviewHealthReport,
  KnowledgeReviewProjectHealth,
} from '../api/use-knowledge-review'

let report: { data?: KnowledgeReviewHealthReport; isLoading: boolean; isError: boolean }
let names: { data?: Map<string, string> }

let ask: {
  mutate: ReturnType<typeof vi.fn>
  isPending: boolean
  isError: boolean
  error: unknown
  data?: { calibration_fqn: string; probes: number; requested_by: string; requested_at: string }
}

vi.mock('../api/use-knowledge-review', () => ({
  useKnowledgeReview: () => report,
  useProjectNamesEverywhere: () => names,
  useRequestCalibration: () => ask,
}))

import { KnowledgeReviewSection } from './KnowledgeReviewSection'

const HOUR_MS = 3_600_000
const AI_COUNCIL = '11111111-1111-1111-1111-111111111111'
const KEYCLOAK = '22222222-2222-2222-2222-222222222222'
const BIG_CRM = '33333333-3333-3333-3333-333333333333'
const GONE = '44444444-4444-4444-4444-444444444444'

const NOT_REACHED =
  'OutOfBandWorkerOutOfDate: the agent-job-worker on the host is older than this release; restart it from this release'

function ago(hours: number): string {
  return new Date(Date.now() - hours * HOUR_MS).toISOString()
}

const LIVE_PROMPT = 'kr-1a2b3c4d5e6f7a8b'

function calibration(over: Partial<KnowledgeReviewCalibration> = {}): KnowledgeReviewCalibration {
  return {
    state: 'none',
    reason: '',
    probes: 0,
    answered: 0,
    unanswered: 0,
    replaced: 0,
    named: 0,
    named_other: 0,
    unreplaced: 0,
    claimed: 0,
    change_share: 0,
    tpr_lower: null,
    fpr_upper: null,
    precision_lower: null,
    prompt_identity: '',
    model: '',
    finished_at: '',
    live_prompt_identity: '',
    live_model: '',
    code_outdated: 0,
    code_marked: 0,
    code_holds: 0,
    code_wrong: 0,
    wrong_marks_per_100: null,
    wrong_marks_upper: null,
    code_hit_lower: null,
    code_holds_drawn: 'written_with_code',
    second_opinion_needed: null,
    code_task_not_judged: '',
    code_holds_with_diff: 0,
    code_wrong_with_diff: 0,
    diff_pairs: 0,
    diff_pairs_split: 0,
    diff_pairs_hidden: 0,
    diff_unshown: 0,
    diff_split_per_100: null,
    judges_the_diff: null,
    shape: '2026-10-14',
    holds_pool: null,
    holds_pool_at: '',
    fqn: '',
    drawn_code_holds: 0,
    requested_by: '',
    requested_at: '',
    fixture_holds: 0,
    fixture_wrong: 0,
    fixture_grown: 0,
    fixture_grown_marked: 0,
    fixture_outdated: 0,
    fixture_outdated_marked: 0,
    fixture_unmet: 0,
    fixture_wrong_per_100: null,
    fixture_grown_per_100: null,
    fixture_wrong_upper: null,
    fixture_grown_upper: null,
    fixture_control: null,
    more_code_is_not_outdated: null,
    drawn_fixtures: 0,
    carried: 0,
    carried_from: '',
    ...over,
  }
}

function health(over: Partial<KnowledgeReviewProjectHealth> = {}): KnowledgeReviewProjectHealth {
  return {
    project_id: AI_COUNCIL,
    state: 'idle',
    state_reason: '',
    waiting: 0,
    leased: 0,
    waiting_for_worker: 0,
    waiting_to_retry: 0,
    oldest_event_at: '',
    oldest_cause: '',
    latest_cause: '',
    latest_cause_at: '',
    timed_from_raise: 0,
    verdicts: 0,
    closed: 0,
    failed: 0,
    compared: 0,
    agreed: 0,
    agreement: null,
    agreement_lower_bound: null,
    calibration: calibration(),
    applied: 0,
    held: 0,
    awaiting_application: 0,
    mismatched: 0,
    raised_by_reason: {},
    carried: 0,
    carry_holdouts_answered: 0,
    carry_holdouts_agreed: 0,
    carry_paused: false,
    carry_agreement: null,
    checks_pending: 0,
    // Made at the call, not at import: the panel words its age (KR-37).
    checks_pending_at: new Date(Date.now() - 5 * 60_000).toISOString(),
    checks_measured: 0,
    checks_unreadable: 0,
    checks_unreadable_why: '',
    oversized_entries: 0,
    oversized_at: new Date(Date.now() - 5 * 60_000).toISOString(),
    raises_closed: 0,
    raises_confirmed: 0,
    raises_unconfirmed: 0,
    raises_unreadable: 0,
    raises_unreadable_why: '',
    probes_today: 0,
    lines_worked_on: 0,
    lines_inactive: 0,
    closed_line_inactive: 0,
    waiting_code: 0,
    waiting_pairs: 0,
    probes_waiting: 0,
    taken_today_code: 0,
    taken_today_pairs: 0,
    ...over,
  }
}

function give(projects: KnowledgeReviewProjectHealth[], over: Partial<KnowledgeReviewHealthReport> = {}) {
  report = {
    data: {
      projects,
      window_seconds: 604_800,
      as_of: new Date().toISOString(),
      precision_confidence: 0.95,
      code_holds_to_draw: 35,
      entry_max_chars: 160_000,
      ...over,
    },
    isLoading: false,
    isError: false,
  }
}

function block(projectId: string): HTMLElement {
  return screen.getByTestId(`knowledge-review-project-${projectId}`)
}

beforeEach(() => {
  ask = { mutate: vi.fn(), isPending: false, isError: false, error: null, data: undefined }
  names = {
    data: new Map([
      [AI_COUNCIL, 'ai-council'],
      [KEYCLOAK, 'keycloak'],
      [BIG_CRM, 'big-crm'],
    ]),
  }
  give([])
})

describe('KnowledgeReviewSection', () => {
  it('says what the sweeps raised for review, per reason (KC-2.20)', () => {
    give([health({ raised_by_reason: { code_changed: 3, similar_entry: 5 } })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)
    expect(within(block(AI_COUNCIL)).getByTestId('knowledge-review-raised')).toHaveTextContent(
      'Raised for review in the last 7 days: 3 because the code an entry refers to changed; 5 because a new entry resembles another.',
    )
  })

  it('words the old base as the backlog nobody checked yet, most read first (KC-3.1)', () => {
    give([health({ raised_by_reason: { old_base: 1537 } })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)
    expect(within(block(AI_COUNCIL)).getByTestId('knowledge-review-raised')).toHaveTextContent(
      '1,537 because nobody has checked an entry against the code yet (the old base, most read first)',
    )
  })

  it('words an entry only a change check certified as asked whole once (KC-2.35)', () => {
    give([health({ raised_by_reason: { change_checked_only: 351 } })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)
    expect(within(block(AI_COUNCIL)).getByTestId('knowledge-review-raised')).toHaveTextContent(
      "351 because only a change to an entry's code was ever checked, never the entry itself (asked whole once, most read first)",
    )
  })

  it('words a retired reason as retired, not as its code — the window still holds them', () => {
    give([health({ raised_by_reason: { unchecked: 1054, entry_changed: 2 } })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)
    const line = within(block(AI_COUNCIL)).getByTestId('knowledge-review-raised')
    expect(line).toHaveTextContent(
      '1,054 because an entry was saved and never checked (a reason review no longer raises)',
    )
    expect(line).toHaveTextContent("2 because an entry's text was edited (a reason review no longer raises)")
  })

  it('says it has no words for a reason it does not know, rather than printing the bare code', () => {
    give([health({ raised_by_reason: { brand_new_reason: 4 } })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)
    expect(within(block(AI_COUNCIL)).getByTestId('knowledge-review-raised')).toHaveTextContent(
      '4 for a reason this page has no words for yet (brand_new_reason)',
    )
  })

  it('says so when nothing was raised, rather than showing nothing', () => {
    give([health()])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)
    expect(within(block(AI_COUNCIL)).getByTestId('knowledge-review-raised')).toHaveTextContent(
      'Nothing was raised for review in the last 7 days.',
    )
  })

  it('says what became of the answers and links the project\'s journal (KC-2.7)', () => {
    give([health({ applied: 12, held: 340, awaiting_application: 4 })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)
    const applications = within(block(AI_COUNCIL)).getByTestId('knowledge-review-applications')
    expect(applications).toHaveTextContent('12 verdicts applied in the last 7 days; 340 held by the second opinion and 4 not judged yet.')
    expect(within(applications).getByRole('link', { name: 'Open the knowledge review' })).toHaveAttribute(
      'href', `/projects/${AI_COUNCIL}/knowledge-review`,
    )
    expect(within(block(AI_COUNCIL)).queryByTestId('knowledge-review-mismatched')).not.toBeInTheDocument()
  })

  it('raises the alarm for an application that read back different (R-KR-24)', () => {
    give([health({ mismatched: 1 })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)
    expect(within(block(AI_COUNCIL)).getByTestId('knowledge-review-mismatched')).toHaveTextContent(
      '1 applied verdict reads back different from what was written',
    )
  })

  it('says it is reading while the report is on its way', () => {
    report = { isLoading: true, isError: false }
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)
    expect(screen.getByText(/Reading the review queue/)).toBeInTheDocument()
  })

  it('does not read an unanswered report as a working review', () => {
    report = { isLoading: false, isError: true }
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)
    expect(screen.getByText('The report could not be read')).toBeInTheDocument()
    expect(screen.getByText(/not that it is working/)).toBeInTheDocument()
    expect(screen.getByTestId('knowledge-review-blind-spot')).toBeInTheDocument()
  })

  it('says an empty week is empty, without calling it healthy', () => {
    give([])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)
    expect(screen.getByText('No review requests in the last 7 days')).toBeInTheDocument()
    // Nothing raised and nothing ended is not a verdict on the review: the rail stays neutral.
    expect(screen.getByTestId('knowledge-review-empty').className).not.toMatch(/emerald/)
    expect(screen.getByTestId('knowledge-review-blind-spot')).toBeInTheDocument()
  })

  it('says a review the worker could not reach is not working, in the run’s own words', () => {
    give([
      health({
        state: 'waiting_for_worker', state_reason: NOT_REACHED, waiting: 24, waiting_for_worker: 24,
        oldest_event_at: ago(5), oldest_cause: NOT_REACHED,
        latest_cause: NOT_REACHED, latest_cause_at: ago(0.1),
      }),
    ])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)
    const it_ = block(AI_COUNCIL)
    expect(it_).toHaveAttribute('data-state', 'waiting_for_worker')
    expect(within(it_).getByText('ai-council')).toBeInTheDocument()
    expect(within(it_).getByText('Not working')).toBeInTheDocument()
    expect(within(it_).getAllByText(NOT_REACHED).length).toBeGreaterThan(0)
    expect(within(it_).getByTestId('knowledge-review-figure-waiting')).toHaveTextContent('24')
    expect(within(it_).getByTestId('knowledge-review-figure-waiting_for_worker')).toHaveTextContent('24')
  })

  it('says "not working" lasts only until a run of the project reaches a reviewer again (KR-21)', () => {
    give([
      health({
        state: 'waiting_for_worker', state_reason: NOT_REACHED, waiting: 3, waiting_for_worker: 1,
        oldest_event_at: ago(5), latest_cause: NOT_REACHED, latest_cause_at: ago(0.1),
      }),
    ])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)
    const it_ = block(AI_COUNCIL)
    expect(it_).toHaveTextContent('No run has reached a reviewer since the word below was written')
    expect(it_).not.toHaveTextContent(/its last run could not reach a reviewer/i)
    const blind = screen.getByTestId('knowledge-review-blind-spot')
    expect(blind).toHaveTextContent('lasts until a run of the project reaches a reviewer again')
    expect(blind).not.toHaveTextContent(/the last run.s word/)
  })

  it('knows no deadline: a long wait is reported, never judged (KC-2.21)', () => {
    give([health({ project_id: KEYCLOAK, state: 'working', waiting: 5, oldest_event_at: ago(30) })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)
    const it_ = block(KEYCLOAK)
    expect(within(it_).getByTestId('knowledge-review-oldest')).toHaveTextContent(/^The oldest has waited 30 h/)
    expect(it_).toHaveTextContent(
      /taken within the project.s daily budget: what a person asked for, then what agents were shown lately; inside each, a change before the backlog and a code task before a pair \(KR-23\), then the most shown and the oldest change\./,
    )
    expect(it_).not.toHaveTextContent(/alarm|stall|target/i)
    expect(screen.getByTestId('knowledge-review-ledger')).not.toHaveTextContent(/alarm|target/i)
  })

  it('puts the projects that need someone first', () => {
    give([
      health({ project_id: AI_COUNCIL, state: 'idle', verdicts: 3 }),
      health({ project_id: KEYCLOAK, state: 'working', waiting: 2, oldest_event_at: ago(0.5) }),
      health({
        project_id: BIG_CRM, state: 'waiting_for_worker', state_reason: NOT_REACHED, waiting: 1,
        waiting_for_worker: 1, oldest_event_at: ago(0.5),
      }),
    ])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)
    const order = screen
      .getAllByTestId(/^knowledge-review-project-/)
      .map((el) => el.getAttribute('data-testid')?.replace('knowledge-review-project-', ''))
    expect(order).toEqual([BIG_CRM, KEYCLOAK, AI_COUNCIL])
  })

  it('counts the verdicts of the window, and says none when there were none', () => {
    give([
      health({ project_id: AI_COUNCIL, state: 'idle', verdicts: 4 }),
      health({ project_id: KEYCLOAK, state: 'working', waiting: 2, oldest_event_at: ago(0.5) }),
    ])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)
    expect(within(block(AI_COUNCIL)).getByTestId('knowledge-review-verdicts')).toHaveTextContent('4 verdicts in the last 7 days')
    expect(within(block(KEYCLOAK)).getByTestId('knowledge-review-verdicts')).toHaveTextContent('0 verdicts in the last 7 days')
  })

  it('reads the window from the report, not from itself', () => {
    give([health({ state: 'idle', verdicts: 1 })], { window_seconds: 172_800 })
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)
    expect(screen.getByTestId('knowledge-review-ledger')).toHaveTextContent(/window\s*2 days/i)
    expect(within(block(AI_COUNCIL)).getByTestId('knowledge-review-verdicts')).toHaveTextContent('1 verdict in the last 2 days')
  })

  it('says how old the oldest wait is and what a run last said about it', () => {
    give([
      health({
        state: 'working', waiting: 2, waiting_to_retry: 1, oldest_event_at: ago(2.25),
        oldest_cause: 'the reviewer gave no answer',
      }),
    ])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)
    const oldest = within(block(AI_COUNCIL)).getByTestId('knowledge-review-oldest')
    expect(oldest).toHaveTextContent('2 h 15 min')
    expect(oldest).toHaveTextContent('the reviewer gave no answer')
  })

  it('says when no run has taken the oldest request yet', () => {
    give([health({ state: 'working', waiting: 1, oldest_event_at: ago(0.5) })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)
    expect(within(block(AI_COUNCIL)).getByTestId('knowledge-review-oldest')).toHaveTextContent(
      /no run has taken it yet/,
    )
  })

  it('names the requests timed from their raise, so the waits are read as approximate', () => {
    give([health({ state: 'working', waiting: 3, timed_from_raise: 3, oldest_event_at: ago(1) })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)
    expect(within(block(AI_COUNCIL)).getByText(/3 of the waiting requests were raised before/)).toBeInTheDocument()
  })

  it('counts the requests that ended without a verdict beside the verdicts', () => {
    give([health({ state: 'idle', verdicts: 1, closed: 2, failed: 1 })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)
    const ended = within(block(AI_COUNCIL)).getByTestId('knowledge-review-ended')
    expect(ended).toHaveTextContent(/2 ended without a verdict/)
    expect(ended).toHaveTextContent(/1 failed for good/)
  })

  it('shows a project missing from the project list by its id', () => {
    give([health({ project_id: GONE, state: 'working', waiting: 1, oldest_event_at: ago(0.2) })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)
    const it_ = block(GONE)
    expect(within(it_).getByText(GONE)).toBeInTheDocument()
    expect(within(it_).getByText(/not in the project list/)).toBeInTheDocument()
  })

  it('says a project that switched its review off is paused, and puts it after everyone who must act (KC-2.18)', () => {
    give([
      health({ project_id: AI_COUNCIL, state: 'paused', waiting: 605 }),
      health({ project_id: KEYCLOAK, state: 'idle' }),
    ])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)
    const paused = block(AI_COUNCIL)
    expect(within(paused).getByText('Paused')).toBeInTheDocument()
    expect(paused).toHaveTextContent(/switched its knowledge review off in Settings/)
    expect(paused).toHaveTextContent(/605 requests stay as they are until it is switched on/)
    expect(paused).not.toHaveTextContent(/Not working|alarm/)
    const order = screen
      .getAllByTestId(/^knowledge-review-project-/)
      .map((el) => el.getAttribute('data-testid')?.replace('knowledge-review-project-', ''))
    expect(order).toEqual([KEYCLOAK, AI_COUNCIL])
  })

  it('keeps a state it does not know visible as it was sent', () => {
    give([health({ state: 'draining', waiting: 1, oldest_event_at: ago(0.2) })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)
    expect(within(block(AI_COUNCIL)).getByText('draining')).toBeInTheDocument()
  })
})

describe('verdicts carried without a model (KR-12)', () => {
  function carry(): HTMLElement {
    return within(block(AI_COUNCIL)).getByTestId('knowledge-review-carry')
  }

  it('says what was carried, and that too few holdouts were answered to be a share', () => {
    give([health({ carried: 3, carry_holdouts_answered: 12, carry_holdouts_agreed: 12 })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(carry().textContent).toMatch(/^3 verdicts carried without a model in the last 7 days/)
    expect(carry().textContent).toMatch(/holdout agreement — \(12 answered, fewer than 40\)/)
    expect(carry().textContent).not.toMatch(/0 ?%|100 ?%/)
    expect(carry().dataset.verdict).toBe('unmeasured')
  })

  it('says how the holdouts agreed once there are enough of them', () => {
    give([health({ carried: 41, carry_holdouts_answered: 50, carry_holdouts_agreed: 47, carry_agreement: 0.94 })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(carry().textContent).toMatch(/holdout agreement 47 of 50 \(94%\)/)
    expect(carry().dataset.verdict).toBe('carrying')
    expect(carry().className).not.toMatch(/amber/)
  })

  it('says carrying is paused, and why, when the holdouts disagree', () => {
    give([health({
      carried: 2, carry_holdouts_answered: 40, carry_holdouts_agreed: 35, carry_agreement: 0.875, carry_paused: true,
    })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(carry().textContent).toMatch(/Carry paused: agreement below 90% on the last 40 holdouts/)
    expect(carry().dataset.verdict).toBe('paused')
    expect(carry().className).toMatch(/amber/)
  })
})

describe('checks the line outran (KR-14)', () => {
  function checks(): HTMLElement {
    return within(block(AI_COUNCIL)).getByTestId('knowledge-review-checks')
  }

  it('says nothing was waiting, as a number, not as silence', () => {
    give([health()])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(checks().textContent).toMatch(
      /^0 checks completed from git without a model in the last 7 days; 0 still name code not compared yet, as of the last pass 5m ago\.$/,
    )
    expect(checks().dataset.verdict).toBe('clear')
  })

  it('says the number is the last pass’s, with the moment of that pass at hand (KR-37)', () => {
    const at = new Date(Date.now() - 2 * 3_600_000).toISOString()
    give([health({ checks_pending: 4, checks_pending_at: at })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(checks().textContent).toMatch(/; 4 still name code not compared yet, as of the last pass 2h ago\./)
    expect(within(checks()).getByTitle(at)).toBeTruthy()
  })

  it('names the entries too long for one review, with the server\'s bound and the pass\'s age (KR-49)', () => {
    const at = new Date(Date.now() - 2 * 3_600_000).toISOString()
    give([health({ oversized_entries: 27, oversized_at: at })], { entry_max_chars: 123_456 })
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    const line = screen.getByTestId('knowledge-review-oversized')
    expect(line.textContent).toBe(
      '27 entries are longer than one review reads (123,456 characters) and are not reviewed, as of the last pass 2h ago.',
    )
    expect(within(line).getByTitle(at)).toBeTruthy()
  })

  it('says nothing of oversized entries when there are none, and "not measured" when no pass counted (KR-49)', () => {
    give([health({ oversized_entries: 0 })])
    const { unmount } = render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)
    expect(screen.queryByTestId('knowledge-review-oversized')).toBeNull()
    unmount()

    give([health({ oversized_entries: null, oversized_at: '' })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)
    const line = screen.getByTestId('knowledge-review-oversized')
    expect(line.dataset.verdict).toBe('unmeasured')
    expect(line.textContent).not.toMatch(/\b0 entr/)
  })

  it('says a count no pass made is not measured, never zero (KR-37)', () => {
    give([health({ checks_measured: 2, checks_pending: null, checks_pending_at: '' })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(checks().textContent).toMatch(
      /^2 checks completed from git without a model in the last 7 days; how many still name code not compared yet is not measured yet: no pass has counted them\.$/,
    )
    expect(checks().textContent).not.toMatch(/\b0 still name/)
    expect(checks().dataset.verdict).toBe('unmeasured')
  })

  it('says what was completed and what still waits', () => {
    give([health({ checks_measured: 9, checks_pending: 2 })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(checks().textContent).toMatch(/^9 checks completed from git without a model in the last 7 days; 2 still name/)
    expect(checks().dataset.verdict).toBe('pending')
    expect(checks().className).not.toMatch(/amber/)
  })

  it('says what the last pass could not ask git, with why, where the reader looks', () => {
    give([health({ checks_pending: 3, checks_unreadable: 3, checks_unreadable_why: 'the project has no repository r9' })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(checks().textContent).toMatch(/The last pass could not ask git about 3: the project has no repository r9\./)
    expect(checks().dataset.verdict).toBe('unreadable')
    expect(checks().className).toMatch(/amber/)
  })

  it('lets a reason naming a long path wrap inside the column (390 px, 2026-10-23)', () => {
    give([health({ checks_unreadable: 1, checks_unreadable_why: 'no file for a/very.long.dotted.identifier' })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(checks().className).toMatch(/\[overflow-wrap:anywhere\]/)
  })
})

describe('raises git did not confirm (KR-17)', () => {
  function raises(): HTMLElement {
    return within(block(AI_COUNCIL)).getByTestId('knowledge-review-raises')
  }

  it('says nothing was closed, as a number, not as silence', () => {
    give([health()])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(raises().textContent).toMatch(
      /^0 code tasks closed without a model in the last 7 days — git showed no change to the files of the code the graph said moved; the last pass: 0 confirmed by git, 0 not\.$/,
    )
    expect(raises().dataset.verdict).toBe('clear')
  })

  it('says what was closed and what the last pass judged', () => {
    give([health({ raises_closed: 1, raises_confirmed: 4, raises_unconfirmed: 1 })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(raises().textContent).toMatch(/^1 code task closed without a model in the last 7 days/)
    expect(raises().textContent).toMatch(/the last pass: 4 confirmed by git, 1 not\.$/)
    expect(raises().dataset.verdict).toBe('closed')
    expect(raises().className).not.toMatch(/amber/)
  })

  it('says what the last pass could not judge, with why, where the reader looks', () => {
    give([health({ raises_unreadable: 2, raises_unreadable_why: 'the project has no repository r9' })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(raises().textContent).toMatch(/ It could not judge 2: the project has no repository r9\.$/)
    expect(raises().dataset.verdict).toBe('unreadable')
    expect(raises().className).toMatch(/amber/)
  })

  it('lets a reason naming a long identifier wrap inside the column (live at 390 px, 2026-10-23)', () => {
    give([health({
      raises_unreadable: 1,
      raises_unreadable_why: 'the line holds no file for python_function/ai-council.services.forge_service.gitlab.provider.X',
    })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(raises().className).toMatch(/\[overflow-wrap:anywhere\]/)
  })
})

describe('lines nobody works on (KR-16)', () => {
  function lines(): HTMLElement {
    return within(block(AI_COUNCIL)).getByTestId('knowledge-review-lines')
  }

  it('says no pass has judged the lines yet, rather than zero lines', () => {
    give([health()])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(lines().textContent).toBe('No pass has judged which lines anybody works on yet.')
    expect(lines().dataset.verdict).toBe('unjudged')
  })

  it('says which lines the last pass served, which it did not, and what it closed on them', () => {
    give([health({ lines_worked_on: 6, lines_inactive: 80, closed_line_inactive: 2 })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(lines().textContent).toBe(
      'The last pass served 6 lines somebody works on and left 80 alone — nobody asked about them or read '
        + 'on them inside the activity window, and each is still at the commit it was first seen at or has no '
        + 'commit inside that window, so nothing is raised there; 2 standing tasks on them closed in the last '
        + '7 days.',
    )
    expect(lines().dataset.verdict).toBe('closed')
    expect(lines().className).not.toMatch(/amber/)
  })

  it('says every line is served, at zero closures, as numbers', () => {
    give([health({ lines_worked_on: 1, lines_inactive: 0 })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(lines().textContent).toMatch(/^The last pass served 1 line somebody works on and left 0 alone/)
    expect(lines().textContent).toMatch(/0 standing tasks on them closed in the last 7 days\.$/)
    expect(lines().dataset.verdict).toBe('clear')
  })

  it('speaks of one idle line as one (live 2026-10-27: «left 1 alone … tasks on them»)', () => {
    give([health({ lines_worked_on: 2, lines_inactive: 1, closed_line_inactive: 1 })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(lines().textContent).toMatch(
      /left 1 alone — nobody asked about it or read on it inside the activity window, and it is still at the commit it was first seen at or has no commit inside that window,/,
    )
    expect(lines().textContent).toMatch(/; 1 standing task on it closed in the last 7 days\.$/)
  })

  it('lets the sentence wrap inside the column at 390 px', () => {
    give([health({ lines_worked_on: 6, lines_inactive: 80 })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(lines().className).toMatch(/\[overflow-wrap:anywhere\]/)
  })
})

describe('second opinions (R-KR-19)', () => {
  it('says when no verdict took a second opinion, and when one is asked', () => {
    give([health()])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    const line = within(block(AI_COUNCIL)).getByTestId('knowledge-review-agreement')
    expect(line.textContent).toMatch(/No second opinion in the last 7 days/)
    expect(line.textContent).toMatch(/only where the project names a second-opinion model, and only about a verdict that marks an entry/)
    expect(line.textContent).not.toMatch(/hide/)
  })

  it('shows how many second opinions agreed and the share they show', () => {
    give([health({ compared: 10, agreed: 9, agreement: 0.9, agreement_lower_bound: 0.6058 })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    const line = within(block(AI_COUNCIL)).getByTestId('knowledge-review-agreement')
    expect(line.textContent).toMatch(/9 of 10/)
    expect(line.textContent).toMatch(/0\.61\.$/)
  })

  it('judges no share against a floor: no share gates anything since KC-2.19', () => {
    give([health({ compared: 20, agreed: 20, agreement: 1, agreement_lower_bound: 0.8609 })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    const line = within(block(AI_COUNCIL)).getByTestId('knowledge-review-agreement')
    expect(line.textContent).toMatch(/0\.86\.$/)
    expect(screen.queryByText(/floor/)).toBeNull()
  })

  it('says nothing about holding verdicts back: marks apply on their own (KC-2.19)', () => {
    give([
      health({ project_id: AI_COUNCIL, compared: 10, agreed: 9, agreement: 0.9, agreement_lower_bound: 0.6058 }),
      health({ project_id: KEYCLOAK }),
    ])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(screen.queryByTestId('knowledge-review-holds')).toBeNull()
    expect(screen.queryByText(/automatic application/)).toBeNull()
  })

  it('names no floor in the ledger: nothing is applied or held by one (KC-2.19)', () => {
    give([health()])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(screen.getByTestId('knowledge-review-ledger').textContent).not.toMatch(/floor/)
  })
})

describe('the reviewer measured on the base’s own answers (R-KR-20)', () => {
  function measurement(projectId = AI_COUNCIL): HTMLElement {
    return within(block(projectId)).getByTestId('knowledge-review-calibration')
  }

  it('says the reviewer is not measured yet, and that a set is drawn for the one answering now', () => {
    give([health({ calibration: calibration({ live_model: 'claude-sonnet-5', live_prompt_identity: LIVE_PROMPT }) })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    const line = measurement()
    expect(line.dataset.state).toBe('none')
    expect(line.textContent).toMatch(/has not been measured on the base’s own answers here yet|has not been measured on the base's own answers here yet/)
    expect(line.textContent).toMatch(/drawn for it at the next sweep/)
    expect(line.textContent).toMatch(new RegExp(`Answering now: claude-sonnet-5 with prompt ${LIVE_PROMPT}\\.`))
  })

  it('does not promise a set while no reviewer has answered the project', () => {
    give([health()])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    const line = measurement()
    expect(line.textContent).toMatch(/drawn once a reviewer has answered here/)
    expect(line.textContent).toMatch(/No reviewer has answered this project's queue in the last 7 days/)
  })

  it('says why nothing can be measured, in graph-service’s words', () => {
    const why = 'the base declares no supersession whose replaced entry is still live and unchanged, so there is nothing the reviewer\'s «replaced» can be checked against'
    give([health({ calibration: calibration({ state: 'no_set', reason: why }) })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(within(measurement()).getByText(why)).toBeInTheDocument()
  })

  it('shows a running measurement by its progress, never by counts it has not scored yet', () => {
    give([health({ calibration: calibration({ state: 'running', probes: 420, answered: 37 }) })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    const line = measurement()
    expect(line.textContent).toMatch(/37 of 420\s*probes answered/)
    const bar = within(line).getByRole('progressbar')
    expect([bar.getAttribute('aria-valuenow'), bar.getAttribute('aria-valuemax')]).toEqual(['37', '420'])
    expect(line.textContent).not.toMatch(/declares replaced|at least|at most/)
    expect(line.textContent).not.toMatch(/carried/)
  })

  it('judges a requirement as soon as its own probes are closed, while the rest still runs (KR-18)', () => {
    give([health({ calibration: calibration({
      state: 'running', probes: 398, answered: 120,
      replaced: 27, named: 21, unreplaced: 133, claimed: 8, change_share: 0.018,
      tpr_lower: 0.6, fpr_upper: 0.11, precision_lower: 0.095,
      code_holds_drawn: 'derived_from_code', second_opinion_needed: true, code_task_not_judged: '',
      fixture_holds: 40, fixture_wrong: 3, fixture_outdated: 24, fixture_outdated_marked: 24,
      fixture_grown: 32, fixture_grown_marked: 1, drawn_fixtures: 115,
      fixture_wrong_per_100: 7.5, fixture_wrong_upper: 12.6, fixture_control: true,
      fixture_grown_per_100: 3.1, fixture_grown_upper: 9.1, more_code_is_not_outdated: true,
    }) })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    const line = measurement()
    expect(within(line).getByTestId('knowledge-review-calibration-still-running').textContent).toMatch(
      /The set is still running: 120 of 398\s*probes answered/,
    )
    expect(line.textContent).toMatch(/of 27\s*entries the base declares replaced/i)
    expect(within(line).getByTestId('knowledge-review-calibration-fixtures-holds')).toHaveTextContent(
      /more than five, so a second opinion is needed \(R-KR-51\)/,
    )
  })

  it('says what share of today went to the measurement (KR-18)', () => {
    give([health({ probes_today: 5 })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(within(block(AI_COUNCIL)).getByTestId('knowledge-review-today-by-kind')).toHaveTextContent(
      /5 measurement probes — the accuracy instrument's share/,
    )
  })

  it('says what waits by kind — code tasks, pairs, probes (KR-23)', () => {
    give([health({ waiting: 2279, waiting_code: 678, waiting_pairs: 1601, probes_waiting: 306 })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(within(block(AI_COUNCIL)).getByTestId('knowledge-review-waiting-by-kind').textContent).toMatch(
      /^2,279 entries wait for review: 678 code tasks, 1,601 pairs, and 306 measurement probes\. A code task asks whether an entry still holds against its code; a pair asks whether two entries say the same thing\.$/,
    )
  })

  it('says where today\'s budget went by kind (KR-23)', () => {
    give([health({ waiting: 3, waiting_code: 3, taken_today_code: 9, taken_today_pairs: 119, probes_today: 72 })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(within(block(AI_COUNCIL)).getByTestId('knowledge-review-today-by-kind').textContent).toMatch(
      /Of today's budget, 200 went to the reviewer: 9 code tasks, 119 pairs and 72 measurement probes/,
    )
  })

  it('says probes wait even when no request does, and nothing of today when nothing was taken', () => {
    give([health({ waiting: 0, probes_waiting: 4 })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(within(block(AI_COUNCIL)).getByTestId('knowledge-review-waiting-by-kind').textContent).toMatch(
      /^0 entries wait for review: 0 code tasks, 0 pairs, and 4 measurement probes\./,
    )
    expect(within(block(AI_COUNCIL)).queryByTestId('knowledge-review-today-by-kind')).toBeNull()
  })

  it('says which answers of a running set were carried, not asked (KC-2.36)', () => {
    give([health({ calibration: calibration({ state: 'running', probes: 371, answered: 256, carried: 256 }) })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(measurement().textContent).toMatch(
      /256 of 371\s*probes answered — 256 of them carried from the set before it, the same reviewer, the entries unchanged\./,
    )
  })

  it('offers to answer a running set now, outside the daily budget, for its own project (R-KR-53)', async () => {
    give([health({ project_id: KEYCLOAK, calibration: calibration({ state: 'running', probes: 282, answered: 0 }) })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    const button = within(measurement(KEYCLOAK)).getByRole('button', { name: 'Measure now' })
    expect(measurement(KEYCLOAK).textContent).toMatch(/answered outside the daily budget/)
    button.click()
    expect(ask.mutate).toHaveBeenCalledWith(KEYCLOAK)
  })

  it('says a set was asked for instead of offering the ask again', () => {
    give([
      health({
        calibration: calibration({ state: 'running', probes: 282, answered: 4, requested_by: 'u-1', requested_at: ago(1) }),
      }),
    ])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    const line = within(measurement()).getByTestId('knowledge-review-calibration-asked')
    expect(line.textContent).toMatch(
      /^A person asked .+ for this set to be answered now: its probes are\s+answered outside the daily budget, one run at a time\.$/,
    )
    expect(within(measurement()).queryByRole('button', { name: 'Measure now' })).toBeNull()
  })

  it("shows the server's sentence when the ask is refused, and says when no set runs any more", () => {
    give([health({ calibration: calibration({ state: 'running', probes: 282, answered: 0 }) })])
    ask.isError = true
    // The client's interceptor puts the server's sentence in the message (AF-141).
    ask.error = new Error('Not allowed to spend past the budget here')
    const { unmount } = render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(within(measurement()).getByRole('alert').textContent).toBe('Not allowed to spend past the budget here')
    unmount()

    ask = { ...ask, isError: false, error: null, data: { calibration_fqn: '', probes: 0, requested_by: '', requested_at: '' } }
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)
    expect(within(measurement()).getByRole('status').textContent).toMatch(/No set is running here any more/)
  })

  it('says why a drawn set waits instead of counting answers that are not coming', () => {
    const why = 'the host worker does not say which prompt it answers with, so the probes wait for a reviewer a measurement can be matched to — restart the worker'
    give([health({ calibration: calibration({ state: 'running', probes: 325, answered: 0, reason: why }) })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    const line = measurement()
    expect(line.textContent).toMatch(/A known-answer set of 325 probes is drawn and waits:/)
    expect(within(line).getByText(why)).toBeInTheDocument()
    expect(line.textContent).not.toMatch(/being measured/)
    expect(within(line).queryByRole('button', { name: 'Measure now' })).toBeNull()
  })

  it('reads a finished measurement as what the reviewer named and claimed, with the bounds it shows', () => {
    give([
      health({
        calibration: calibration({
          state: 'done', probes: 466, answered: 460, unanswered: 6, replaced: 58, named: 50, named_other: 3,
          unreplaced: 402, claimed: 1, change_share: 0.018, tpr_lower: 0.7712, fpr_upper: 0.01175,
          precision_lower: 0.5434, prompt_identity: LIVE_PROMPT, model: 'claude-sonnet-5',
          finished_at: ago(2), live_prompt_identity: LIVE_PROMPT, live_model: 'claude-sonnet-5',
        }),
      }),
    ])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    const line = measurement()
    expect(line.textContent).toMatch(/of 58 entries the base declares replaced, the reviewer named 50 exactly and 3 as replaced by another entry; of 402 it does not, the reviewer called 1 replaced\./)
    expect(line.textContent).toMatch(/6 probes went unanswered and count for nothing/)
    const bounds = within(line).getByTestId('knowledge-review-calibration-bounds').textContent
    expect(bounds).toMatch(/At 95% confidence it names a declared replacement at least 0\.771 of the time/)
    expect(bounds).toMatch(/calls an unreplaced entry replaced at most 0\.012 of the time/)
    expect(bounds).toMatch(/right at least 0\.543 of the time where 1\.8% of entries are replaced\.$/)
    expect(line.textContent).toMatch(new RegExp(`Measured with claude-sonnet-5 with prompt ${LIVE_PROMPT}\\.`))
  })

  describe('the code task (KC-2.6, R-KR-51)', () => {
    function code(): HTMLElement {
      return within(measurement()).getByTestId('knowledge-review-calibration-code')
    }

    it('says what the reviewer marked and that a second opinion is needed past five per hundred', () => {
      give([
        health({
          calibration: calibration({
            state: 'done', code_outdated: 31, code_marked: 24, code_holds: 120, code_wrong: 9,
            wrong_marks_per_100: 7.5, wrong_marks_upper: 12.6, code_hit_lower: 0.6131,
            second_opinion_needed: true,
          }),
        }),
      ])
      render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

      const line = code()
      expect(line.dataset.verdict).toBe('needed')
      expect(line.textContent).toMatch(/of 31 entries the base declares replaced, the reviewer marked 24 outdated \(at least 0\.613 at 95%\); of 120 whose code has not moved since they were written, it marked 9 all the same\./)
      expect(line.textContent).toMatch(/7\.5 wrong marks per hundred \(at most 12\.6 at 95%\): more than five, so a second opinion is needed \(R-KR-51, R-KR-10\)\./)
    })

    it('says no second opinion is needed at five or fewer per hundred', () => {
      give([
        health({
          calibration: calibration({
            state: 'done', code_outdated: 31, code_marked: 30, code_holds: 120, code_wrong: 3,
            wrong_marks_per_100: 2.5, wrong_marks_upper: 6.4, second_opinion_needed: false,
          }),
        }),
      ])
      render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

      expect(code().dataset.verdict).toBe('not-needed')
      expect(code().textContent).toMatch(/five or fewer, so no second opinion is needed/)
    })

    it("shows the share and graph-service's reason when the known answer «holds» was refuted (KC-2.30)", () => {
      const why = 'its entries known to hold were those written together with their code, and all 11 «wrong» marks of the set of 2026-10-14 were right (11 of 11, KC-2.30)'
      give([
        health({
          calibration: calibration({
            state: 'done', code_outdated: 26, code_marked: 16, code_holds: 38, code_wrong: 11,
            wrong_marks_per_100: 28.9, wrong_marks_upper: 43.3, second_opinion_needed: null,
            code_task_not_judged: why,
          }),
        }),
      ])
      render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

      const line = code()
      expect(line.dataset.verdict).toBe('not-judged')
      expect(line.className).not.toMatch(/border-amber/)
      expect(line.textContent).toMatch(/That is 28\.9 marks per hundred — not judged \(R-KR-51, R-KR-10\): /)
      expect(line.textContent).toContain(why)
      expect(line.textContent).not.toMatch(/second opinion is needed/)
    })

    it('judges nothing of its own: how the set was drawn is graph-service\'s to weigh, not the page\'s', () => {
      give([
        health({
          calibration: calibration({
            state: 'done', code_outdated: 18, code_marked: 7, code_holds: 147, code_wrong: 3,
            wrong_marks_per_100: 2.0, wrong_marks_upper: 5.1, code_holds_drawn: '', second_opinion_needed: false,
            code_task_not_judged: '',
          }),
        }),
      ])
      render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

      expect(code().dataset.verdict).toBe('not-needed')
      expect(code().textContent).toMatch(/five or fewer, so no second opinion is needed/)
    })

    it('never reads too few answers as zero wrong marks', () => {
      give([
        health({
          calibration: calibration({ state: 'done', code_outdated: 4, code_marked: 3, code_holds: 12, code_wrong: 0 }),
        }),
      ])
      render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

      expect(code().dataset.verdict).toBe('unmeasured')
      expect(code().textContent).toMatch(/not measurable below 30 such answers/)
      expect(code().textContent).not.toMatch(/second opinion/)
    })

    it('says so when the set measured no code task at all', () => {
      give([health({ calibration: calibration({ state: 'done', replaced: 58, named: 50 }) })])
      render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

      expect(code().textContent).toBe('The code task was not measured in this set.')
      expect(within(measurement()).queryByTestId('knowledge-review-calibration-diff')).toBeNull()
      expect(within(measurement()).queryByTestId('knowledge-review-calibration-next')).toBeNull()
    })
  })

  describe('the code task with a diff (KC-2.30, R-KR-08)', () => {
    function diff(): HTMLElement {
      return within(measurement()).getByTestId('knowledge-review-calibration-diff')
    }

    it.each([
      [true, 'judges-the-change', /more than five, so its answer turns on the diff, not on the entry \(R-KR-08\)/],
      [false, 'judges-the-entry', /five or fewer, so its answer does not turn on the diff \(R-KR-08\)/],
    ])('says what graph-service decided, from the pairs split either way (judges the diff: %s)', (judges, verdict, said) => {
      give([
        health({
          calibration: calibration({
            state: 'done', code_holds: 40, code_holds_with_diff: 38, code_wrong_with_diff: 0,
            diff_pairs: 38, diff_pairs_split: 0, diff_pairs_hidden: judges ? 11 : 1, diff_unshown: 2,
            diff_split_per_100: judges ? 28.9 : 2.6, judges_the_diff: judges,
          }),
        }),
      ])
      render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

      const line = diff()
      expect(line.dataset.verdict).toBe(verdict)
      expect(line.className.includes('border-amber')).toBe(judges)
      expect(line.textContent).toMatch(
        new RegExp(`With a diff: of the 38 entries asked both with the diff of a change they already describe and without it, 0 were marked only with the diff and ${judges ? 11 : 1} only without it\\.`),
      )
      expect(line.textContent).toMatch(new RegExp(`That is ${judges ? '28\\.9' : '2\\.6'} per hundred answered two ways: `))
      expect(line.textContent).toMatch(said)
      expect(line.textContent).toMatch(/2 more were answered with no diff the run could stage and are not counted\./)
    })

    it('never reads too few pairs as a verdict', () => {
      give([
        health({
          calibration: calibration({
            state: 'done', code_holds: 12, code_holds_with_diff: 12, code_wrong_with_diff: 0, diff_pairs: 12,
          }),
        }),
      ])
      render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

      expect(diff().dataset.verdict).toBe('unmeasured')
      expect(diff().textContent).toMatch(/not measurable below 30 pairs/)
      expect(diff().textContent).not.toMatch(/R-KR-08/)
    })

    it('says a set scored before both sides were counted is not measurable, rather than showing a zero', () => {
      give([
        health({
          calibration: calibration({
            state: 'done', code_holds: 38, code_holds_with_diff: 38, diff_pairs: 38, diff_pairs_hidden: null,
          }),
        }),
      ])
      render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

      expect(diff().dataset.verdict).toBe('unmeasured')
      expect(diff().textContent).toMatch(/marked only without it is not counted yet/)
      expect(diff().textContent).not.toMatch(/0 only without it/)
    })

    it('says how far the base is from the next set when the sweep looked for one', () => {
      give([
        health({
          calibration: calibration({
            state: 'done', code_holds: 5, code_wrong: 0, shape: '', holds_pool: 11,
            holds_pool_at: new Date().toISOString(),
          }),
        }),
      ])
      render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

      expect(within(measurement()).getByTestId('knowledge-review-calibration-next').textContent).toMatch(
        /measured again under this reviewer once a draw finds 35 declarations of the base to state as they are; .* it found 11\./,
      )
    })
  })

  describe('statements the code proves (KC-2.36, R-KR-51, R-KR-10)', () => {
    function part(name: string): HTMLElement {
      return within(measurement()).getByTestId(`knowledge-review-calibration-fixtures-${name}`)
    }
    const MEASURED = {
      state: 'done', code_holds_drawn: 'derived_from_code', drawn_fixtures: 115,
      fixture_holds: 40, fixture_grown: 38, fixture_outdated: 20, fixture_outdated_marked: 19,
      fixture_control: true, fixture_unmet: 6,
    }

    it('says a second opinion is needed on the fixtures that hold, under a control that held', () => {
      give([
        health({
          calibration: calibration({
            ...MEASURED, fixture_wrong: 3, fixture_wrong_per_100: 7.5, second_opinion_needed: true,
            fixture_grown_marked: 1, fixture_grown_per_100: 2.6, more_code_is_not_outdated: true,
          }),
        }),
      ])
      render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

      expect(part('holds').dataset.verdict).toBe('needed')
      expect(part('holds').className).toMatch(/border-amber/)
      expect(part('holds').textContent).toMatch(/of 40 declarations stated as the code writes them, the reviewer marked 3 — 7\.5 wrong marks per hundred: more than five, so a second opinion is needed \(R-KR-51\)\./)
      expect(part('grown').dataset.verdict).toBe('holds')
      expect(part('grown').textContent).toMatch(/Of 38 naming two of a class's methods while it declares more, it marked 1 — 2\.6 per hundred: more code than the text names is not read as outdated \(R-KR-10\)\./)
      expect(part('control').dataset.verdict).toBe('holds')
      expect(part('control').textContent).toMatch(/of 20 declarations with a parameter renamed — untrue, so to be marked — it marked 19; it reads the statements\. 6 more were closed unasked: what they state is not, word for word, in the checkout the reviewer read, so they were no known answer\./)
      expect(part('control').textContent).not.toMatch(/code had moved/)
      expect(part('blind-spot').textContent).toMatch(/not measured here/)
    })

    it('says how far a share of none reaches, beside the share and as graph-service bounds it', () => {
      give([
        health({
          calibration: calibration({
            ...MEASURED, fixture_holds: 41, fixture_grown: 32, fixture_wrong: 0, fixture_wrong_per_100: 0,
            fixture_wrong_upper: 7.046, fixture_grown_marked: 0, fixture_grown_per_100: 0, fixture_grown_upper: 8.94,
            second_opinion_needed: false, more_code_is_not_outdated: true,
          }),
        }),
      ])
      render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

      expect(part('holds').textContent).toMatch(
        /the reviewer marked 0 — 0\.0 wrong marks per hundred \(at most 7\.0 at 95%\): five or fewer, so no second opinion is needed/,
      )
      expect(part('grown').textContent).toMatch(/it marked 0 — 0\.0 per hundred \(at most 8\.9 at 95%\):/)
    })

    it('judges nothing when the reviewer does not read the statements, and says so in graph-service\'s words', () => {
      const why = 'the reviewer marked 2 of 20 declarations the code disproves — it does not read the statements, so how few true ones it marks says nothing'
      give([
        health({
          calibration: calibration({
            ...MEASURED, fixture_outdated_marked: 2, fixture_control: false, fixture_wrong: 0,
            fixture_wrong_per_100: 0, fixture_grown_per_100: 0, code_task_not_judged: why,
          }),
        }),
      ])
      render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

      expect(part('holds').dataset.verdict).toBe('not-judged')
      expect(part('holds').textContent).toContain(why)
      expect(part('holds').textContent).not.toMatch(/no second opinion is needed/)
      expect(part('grown').dataset.verdict).toBe('unmeasured')
      expect(part('grown').textContent).toMatch(/not judged while the control does not hold/)
      expect(part('control').dataset.verdict).toBe('fails')
      expect(part('control').className).toMatch(/border-amber/)
    })

    it('never reads too few answers as zero wrong marks', () => {
      give([health({ calibration: calibration({ ...MEASURED, fixture_holds: 12, fixture_control: null }) })])
      render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

      expect(part('holds').dataset.verdict).toBe('unmeasured')
      expect(part('holds').textContent).toMatch(/not measurable below 30 such answers/)
      expect(part('control').textContent).toMatch(/not measured below 15 such answers/)
    })

    it('says when a set drew no fixture at all, and names what was carried', () => {
      give([
        health({
          calibration: calibration({ state: 'done', code_holds_drawn: 'derived_from_code', drawn_fixtures: 0 }),
        }),
      ])
      render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

      const none = within(measurement()).getByTestId('knowledge-review-calibration-fixtures')
      expect(none.dataset.verdict).toBe('unmeasured')
      expect(none.textContent).toMatch(/R-KR-51 and R-KR-10 are not measured/)
    })

    it('says the other answers were carried from the set before it', () => {
      give([health({ calibration: calibration({ ...MEASURED, carried: 254 }) })])
      render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

      expect(within(measurement()).getByTestId('knowledge-review-calibration-carried').textContent).toMatch(
        /The other 254 answers of this set were carried from the set before it/,
      )
    })
  })

  it('writes a small false rate by its significant digits, not as a rounded zero', () => {
    give([health({ calibration: calibration({ state: 'done', unreplaced: 3881, fpr_upper: 0.000771 }) })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(within(measurement()).getByTestId('knowledge-review-calibration-bounds').textContent).toMatch(
      /at most 0\.00077 of the time/,
    )
  })

  it('never turns a bound nothing was asked about into zero', () => {
    give([health({ calibration: calibration({ state: 'done', unreplaced: 40, fpr_upper: 0.072 }) })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    const bounds = within(measurement()).getByTestId('knowledge-review-calibration-bounds').textContent
    expect(bounds).toMatch(/names a declared replacement — not measurable, none was answered —/)
    expect(bounds).toMatch(/is not measurable without both/)
    expect(bounds).not.toMatch(/at least 0\b/)
  })

  it('states the precision as a measurement, judged against no floor', () => {
    give([
      health({
        calibration: calibration({
          state: 'done', replaced: 58, named: 58, unreplaced: 3900, tpr_lower: 0.95, fpr_upper: 0.00077,
          precision_lower: 0.9563, change_share: 0.018,
        }),
      }),
    ])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(within(measurement()).getByTestId('knowledge-review-calibration-bounds').textContent).toMatch(
      /0\.956 of the time where 1\.8% of entries are replaced\.$/,
    )
  })

  it('names who was measured and who answers now side by side, leaving the verdict to graph-service', () => {
    give([
      health({
        calibration: calibration({
          state: 'done', prompt_identity: 'kr-0000000000000old', model: 'claude-sonnet-5',
          live_prompt_identity: LIVE_PROMPT, live_model: 'claude-opus-5-5',
        }),
      }),
    ])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    const line = measurement()
    expect(line.textContent).toMatch(/Measured with claude-sonnet-5 with prompt kr-0000000000000old\./)
    expect(line.textContent).toMatch(new RegExp(`Answering now: claude-opus-5-5 with prompt ${LIVE_PROMPT}\\.`))
  })

  it('says when the worker did not name its prompt or several answered', () => {
    give([
      health({
        calibration: calibration({ state: 'done', model: 'mixed', prompt_identity: 'mixed', live_model: 'claude-sonnet-5' }),
      }),
    ])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    const line = measurement()
    expect(line.textContent).toMatch(/Measured with several models with several prompts\./)
    expect(line.textContent).toMatch(/Answering now: claude-sonnet-5 with a prompt the worker did not name\./)
  })

  it('keeps a measurement state it does not know visible as it was sent', () => {
    give([health({ calibration: calibration({ state: 'paused' }) })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(measurement().textContent).toMatch(/Measurement of the reviewer: paused/)
  })

  it('says when no measurement was reported rather than drawing nothing', () => {
    give([health({ calibration: null })])
    render(<MemoryRouter><KnowledgeReviewSection /></MemoryRouter>)

    expect(measurement().textContent).toMatch(/No measurement of the reviewer was reported/)
  })


})

