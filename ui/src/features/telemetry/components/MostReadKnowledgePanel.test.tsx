/**
 * The panel's non-obvious behaviours (AM-2.3.b-2-b).
 *
 * They exist because of what the aggregate IS rather than how it looks: it outlives
 * the entries it counts, so it can hold reads whose entry is gone; it must stay
 * silent on a project nobody has read from rather than occupying space with a zero;
 * and it must not spend the fold of a page whose subject is the entry list below it.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MostReadKnowledgePanel } from './MostReadKnowledgePanel'
import * as api from '../api/telemetryApi'
import type { KnowledgeAccessItem, KnowledgeAccessResponse } from '../types/telemetry'

/**
 * One row, with every count at rest.
 *
 * The counts default to the PULL channel — asked for by a tool, never pushed — so a
 * test that says nothing about delivery gets a row with nothing to report on, and the
 * depth column and its footer stay out of the way. A test about depth opts in by
 * naming `hook_count` and the tiers, which is the only way those paths are reached.
 *
 * Typed as the wire item rather than spread loose: when the producer grows another
 * field, this one line fails to compile instead of fifteen fixtures quietly standing
 * in for a shape the server no longer sends. That is not theoretical — it is how
 * `unreportable_hook_count` arrived here.
 */
function entry(over: Partial<KnowledgeAccessItem> = {}): KnowledgeAccessItem {
  const access = over.access_count ?? 6
  return {
    fqn: 'p-1::knowledge/decision/habc',
    title: 'Result-side fingerprint',
    type: 'decision',
    access_count: access,
    last_at: Date.now() / 1000 - 3600,
    tool_count: access,
    hook_count: 0,
    unreportable_hook_count: 0,
    silent_client_hook_count: 0,
    shown_whole: 0,
    shown_quoted: 0,
    shown_named: 0,
    not_shown: 0,
    ...over,
  }
}

/**
 * The day this installation's first client reported a render, in epoch seconds.
 *
 * Non-null by default on purpose. `null` is a state about the INSTALLATION — no client
 * has ever reported anything — and it makes every row unreportable no matter what its
 * counts say, so a fixture that carries it silently is a fixture about something else.
 * The tests that mean it name it.
 */
const REPORTS_SINCE = Date.now() / 1000 - 86_400 * 7

/**
 * The ENVELOPE, with every field that is not the test's subject defaulted.
 *
 * The item helper above exists because a fixture spread loose stops compiling
 * against a shape the server no longer sends — its own docstring records
 * `unreportable_hook_count` arriving that way. The envelope had no such helper, so
 * twenty-two literals each restated four constants, and `not_knowledge_count` (reads
 * that named a convention) had to be added to all of them by hand. One helper, one
 * place to add the next field.
 *
 * Zero is the right default for the counts: a test that does not name them is a test
 * about something else, and a non-zero default would put a footnote on every screen
 * these tests look at.
 */
function response(over: Partial<KnowledgeAccessResponse> = {}): KnowledgeAccessResponse {
  return {
    items: [],
    vanished_count: 0,
    vanished_access_count: 0,
    not_knowledge_count: 0,
    not_knowledge_access_count: 0,
    frozen_days: 0,
    days_with_lost_events: 0,
    reports_since: REPORTS_SINCE,
    ...over,
  }
}

function renderPanel() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <MostReadKnowledgePanel projectId="p-1" />
    </QueryClientProvider>,
  )
}

/** Every content assertion below is an assertion about the EXPANDED panel. */
async function expand() {
  fireEvent.click(await screen.findByRole('button', { name: /most-read knowledge/i }))
}

beforeEach(() => {
  vi.restoreAllMocks()
})

it('lists entries by how much they are read, with title and type', async () => {
  vi.spyOn(api, 'getKnowledgeAccess').mockResolvedValue(response({
    items: [entry()],
    vanished_count: 0,
    vanished_access_count: 0,
    frozen_days: 0,
    days_with_lost_events: 0,
    reports_since: REPORTS_SINCE,
  }))

  renderPanel()
  await expand()

  expect(await screen.findByText('Result-side fingerprint')).toBeInTheDocument()
  expect(screen.getByText('6')).toBeInTheDocument()
  expect(screen.getByText('decision')).toBeInTheDocument()
})

describe('collapsed by default', () => {
  /* The page's subject is the entry list underneath; this report is a
     look-it-up-occasionally view, so it may announce itself but may not take the
     fold until asked. */
  it('shows only its header — and how many entries wait behind it', async () => {
    vi.spyOn(api, 'getKnowledgeAccess').mockResolvedValue(response({
      items: [
        entry(),
        entry({
          fqn: 'p-1::knowledge/note/hdef',
          title: 'Branch-scoped knowledge reads',
          type: 'note',
          access_count: 4,
          last_at: Date.now() / 1000 - 7200,
        }),
      ],
      vanished_count: 0,
      vanished_access_count: 0,
      frozen_days: 0,
      days_with_lost_events: 0,
      reports_since: REPORTS_SINCE,
    }))

    renderPanel()

    const toggle = await screen.findByRole('button', { name: /most-read knowledge/i })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(toggle.textContent).toContain('2')
    expect(screen.queryByText('Result-side fingerprint')).not.toBeInTheDocument()

    fireEvent.click(toggle)

    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByText('Result-side fingerprint')).toBeInTheDocument()
    expect(screen.getByText('Branch-scoped knowledge reads')).toBeInTheDocument()
  })
})

it('reports reads whose entry no longer exists instead of hiding them', async () => {
  /* The aggregate outlives its subject by design, so this is a fact about reading,
     not an error. Dropping it would quietly under-report how much the knowledge
     base is used. */
  vi.spyOn(api, 'getKnowledgeAccess').mockResolvedValue(response({
    items: [],
    vanished_count: 2,
    vanished_access_count: 42,
    frozen_days: 0,
    days_with_lost_events: 0,
    reports_since: REPORTS_SINCE,
  }))

  renderPanel()
  await expand()

  const note = await screen.findByText(/42 reads belong to/)
  expect(note).toBeInTheDocument()
  expect(note.textContent).toContain('no longer exist')
})

it('names reads that went to conventions instead of dropping them', async () => {
  /* These entries are ALIVE. They are project conventions, which this panel does not
     rank, and until 2026-09-09 every one of their reads was reported as belonging to
     a deleted entry — 7 856 of 12 136 unresolved reads on the live install. Telling
     the two apart in the producer stopped the false sentence and left the population
     off the page entirely, which is the same reads going unmentioned rather than
     misdescribed. So the assertion is on the SENTENCE, not on the field arriving. */
  vi.spyOn(api, 'getKnowledgeAccess').mockResolvedValue(response({
    items: [],
    not_knowledge_count: 12,
    not_knowledge_access_count: 7856,
  }))

  renderPanel()
  await expand()

  const note = await screen.findByTestId('convention-reads-note')
  /* Since KR-53 telemetry records no address but a knowledge entry's or a rule's, and the ones
     recorded before are gone (migration 025), so every non-knowledge address the count covers is
     a project convention — the sentence names them so, as it did before KR-50 widened it. */
  expect(note.textContent).toContain(
    '7856 reads went to 12 project conventions, which this panel does not rank',
  )
  expect(note.textContent).not.toContain('other address')
})

it('says nothing about conventions when none were read', async () => {
  /* The control, and the reason the line is conditional. A "0 reads went to 0 project
     conventions" footnote on every project page costs every reader and tells none of
     them anything — the same reasoning that keeps the vanished line off a panel with
     nothing vanished. Without this test the conditional could be dropped and the
     test above would still pass.

     One row, not an empty list: with nothing at all the panel does not render, and
     "the note is absent" would then be true for a reason that has nothing to do with
     the note. The subject has to be on screen for its silence to mean anything. */
  vi.spyOn(api, 'getKnowledgeAccess').mockResolvedValue(response({ items: [entry()] }))

  renderPanel()
  await expand()

  expect(screen.queryByTestId('convention-reads-note')).toBeNull()
})

it('says which part of the aggregate can no longer be repaired', async () => {
  /* A frozen day is not an error and not a gap in the chart: its raw events are
     gone, so its counts are correct as of the last reconcile and unrepairable
     afterwards. The sweep always knew this and only wrote it to a log line, so a
     reader comparing two periods could not tell that one had stopped updating. */
  vi.spyOn(api, 'getKnowledgeAccess').mockResolvedValue(response({
    items: [],
    vanished_count: 0,
    vanished_access_count: 3,
    frozen_days: 4,
    days_with_lost_events: 0,
    reports_since: REPORTS_SINCE,
  }))

  renderPanel()
  await expand()

  const note = await screen.findByTestId('frozen-days-note')
  expect(note.textContent).toContain('4 days are')
  expect(note.textContent).toContain('last reconciled')
})

it('names the OTHER loss too, and keeps it apart from freezing', async () => {
  /* A surface can carry a coverage figure and still be blind to another loss on the
     same data — which is exactly how a marker turns into reassurance (AF-371). A
     frozen day lost its raw AFTERWARDS; an under-counted day never received the
     events, so no reconcile recovers it. A reader shown only one reads the other as
     absent. */
  vi.spyOn(api, 'getKnowledgeAccess').mockResolvedValue(response({
    items: [],
    vanished_count: 0,
    vanished_access_count: 3,
    frozen_days: 0,
    days_with_lost_events: 2,
    reports_since: REPORTS_SINCE,
  }))

  renderPanel()
  await expand()

  const note = await screen.findByTestId('days-with-lost-events-note')
  expect(note.textContent).toContain('2 days are')
  expect(note.textContent).toContain('no reconcile recovers this')
  // The two are separate claims: this day is NOT frozen, and saying so would be
  // a different — and here false — statement about the same aggregate.
  expect(screen.queryByTestId('frozen-days-note')).toBeNull()
})

it('says WHICH population the coverage figures count', async () => {
  /* Both figures are install-wide and this panel is per-project — `ingest_gap`
     carries no project id, the reconcile ledger is keyed by day alone. Measured
     2026-08-26 against the live stack: three projects, 17 / 0 / 0 items, the same
     figure 3 on all three. A reader standing on a project page reads a number as
     being about that project unless told otherwise, so the qualifier is the whole
     difference between a fact and a misreading.

     Both notes are asserted together on purpose: qualifying one and not the other
     turns the silence of the second into a claim that IT is project-scoped. */
  vi.spyOn(api, 'getKnowledgeAccess').mockResolvedValue(response({
    items: [],
    vanished_count: 0,
    vanished_access_count: 3,
    frozen_days: 2,
    days_with_lost_events: 3,
    reports_since: REPORTS_SINCE,
  }))

  renderPanel()
  await expand()

  const lost = await screen.findByTestId('days-with-lost-events-note')
  const frozen = await screen.findByTestId('frozen-days-note')
  expect(lost.textContent).toContain('across this installation')
  expect(frozen.textContent).toContain('across this installation')
  // The control: the numbers are still the ones that were sent, so this test cannot
  // pass on a panel that renders the qualifier and drops the figures.
  expect(lost.textContent).toContain('3 days are')
  expect(frozen.textContent).toContain('2 days are')
})

it('agrees with itself when exactly one day is under-counted', async () => {
  /* The singular path is the one nobody looks at, and the sibling panel shipped
     "1 events never arrived" live for exactly that reason. */
  vi.spyOn(api, 'getKnowledgeAccess').mockResolvedValue(response({
    items: [],
    vanished_count: 0,
    vanished_access_count: 3,
    frozen_days: 0,
    days_with_lost_events: 1,
    reports_since: REPORTS_SINCE,
  }))

  renderPanel()
  await expand()

  const note = await screen.findByTestId('days-with-lost-events-note')
  expect(note.textContent).toContain('1 day is')
  expect(note.textContent).not.toContain('1 days')
  expect(note.textContent).toContain(' its ')
})

it('control: says nothing about under-counting when nothing was lost', async () => {
  vi.spyOn(api, 'getKnowledgeAccess').mockResolvedValue(response({
    items: [],
    vanished_count: 0,
    vanished_access_count: 3,
    frozen_days: 4,
    days_with_lost_events: 0,
    reports_since: REPORTS_SINCE,
  }))

  renderPanel()
  await expand()

  // The frozen note IS there, so the absence below is this note staying silent
  // rather than the panel failing to render its coverage area at all.
  await screen.findByTestId('frozen-days-note')
  expect(screen.queryByTestId('days-with-lost-events-note')).toBeNull()
})

it('says nothing about freezing when nothing is frozen', async () => {
  /* The control: this note must appear because a day froze, not on every load. */
  vi.spyOn(api, 'getKnowledgeAccess').mockResolvedValue(response({
    items: [],
    vanished_count: 0,
    vanished_access_count: 3,
    frozen_days: 0,
    days_with_lost_events: 0,
    reports_since: REPORTS_SINCE,
  }))

  renderPanel()
  await expand()

  await screen.findByText(/3 reads belong to/)
  expect(screen.queryByTestId('frozen-days-note')).toBeNull()
})

it('renders nothing at all on a project nobody has read from', async () => {
  /* A zero row would be indistinguishable from an entry whose accesses were lost
     with a dropped partition — and it would push the entry list down for no gain. */
  vi.spyOn(api, 'getKnowledgeAccess').mockResolvedValue(response({
    items: [],
    vanished_count: 0,
    vanished_access_count: 0,
    frozen_days: 0,
    days_with_lost_events: 0,
    reports_since: REPORTS_SINCE,
  }))

  const { container } = renderPanel()

  await vi.waitFor(() => {
    expect(container.textContent).toBe('')
  })
})

describe('singular wording', () => {
  it('says "1 read" and "1 entry", not "1 reads" and "1 entries"', async () => {
    vi.spyOn(api, 'getKnowledgeAccess').mockResolvedValue(response({
      items: [],
      vanished_count: 1,
      vanished_access_count: 1,
      frozen_days: 0,
      days_with_lost_events: 0,
      reports_since: REPORTS_SINCE,
    }))

    renderPanel()
    await expand()

    const note = await screen.findByText(/1 read belongs to/)
    expect(note.textContent).toContain('1 entry that no longer exists')
  })
})

describe('delivery depth', () => {
  /**
   * The founding case: a reporting client EXISTS on this installation (the watermark
   * is a day), these pushes were made after it started reporting, and none of them
   * came back. Every behaviour below is the difference between "nobody told us" and
   * "shown zero times", which is a claim about the ENTRY built out of a missing report.
   *
   * The watermark is what makes this the loss case rather than the one under
   * `no client has ever reported` further down — the counts here are identical to it.
   */
  it('reads as unreported, never as a bar filled zero percent', async () => {
    vi.spyOn(api, 'getKnowledgeAccess').mockResolvedValue(response({
      items: [entry({ access_count: 12, tool_count: 3, hook_count: 9 })],
      vanished_count: 0,
      vanished_access_count: 0,
      frozen_days: 0,
      days_with_lost_events: 0,
      reports_since: REPORTS_SINCE,
    }))

    renderPanel()
    await expand()

    const cell = await screen.findByTitle(/no client reported/i)
    expect(cell.textContent).toBe('—')
    // The control that makes the assertion above mean something: a 0%-filled track
    // would still be an `img` with a label, so its ABSENCE is what says the panel
    // refused to draw a proportion it does not have.
    expect(screen.queryByRole('img')).toBeNull()

    const note = screen.getByTestId('delivery-channels-note')
    expect(note.textContent).toContain('9 went out through the Read hook')
    expect(note.textContent).toContain('3 were asked for by a tool')
    expect(note.textContent).toContain('No client has reported')
  })

  it('draws the tiers once a client reports, and names what is still unreported', async () => {
    vi.spyOn(api, 'getKnowledgeAccess').mockResolvedValue(response({
      items: [
        entry({
          access_count: 24,
          tool_count: 4,
          hook_count: 20,
          shown_whole: 2,
          shown_quoted: 3,
          shown_named: 6,
          not_shown: 1,
        }),
      ],
      vanished_count: 0,
      vanished_access_count: 0,
      frozen_days: 0,
      days_with_lost_events: 0,
      reports_since: REPORTS_SINCE,
    }))

    renderPanel()
    await expand()

    const bar = await screen.findByRole('img')
    expect(bar.getAttribute('aria-label')).toContain(
      '2 whole, 3 quoted, 6 named, 1 not shown',
    )
    // 20 pushed, 12 accounted for. The residual is the number the whole chain exists
    // to keep sayable, so it is asserted by value and not merely by the word.
    expect(bar.getAttribute('aria-label')).toContain('8 unreported')
    expect(screen.getByTestId('delivery-channels-note').textContent).toContain(
      'accounted for 12 of the 20 pushes',
    )
  })

  it('says nothing about depth for an entry that was never pushed', async () => {
    /* The third state, and the control for the other two: with no push there is no
       question to answer, so an em dash here would invent one. */
    vi.spyOn(api, 'getKnowledgeAccess').mockResolvedValue(response({
      items: [entry({ access_count: 5, tool_count: 5, hook_count: 0 })],
      vanished_count: 0,
      vanished_access_count: 0,
      frozen_days: 0,
      days_with_lost_events: 0,
      reports_since: REPORTS_SINCE,
    }))

    renderPanel()
    await expand()

    await screen.findByText('Result-side fingerprint')
    expect(screen.queryByText('—')).toBeNull()
    expect(screen.queryByRole('img')).toBeNull()
    // Nothing was pushed, so the channels sentence has nothing to divide.
    expect(screen.queryByTestId('delivery-channels-note')).toBeNull()
  })

  it('explains the blank column, and does not claim every row reads an em dash', async () => {
    /* The state of an install whose hooks predate the render report, which is the one
       the panel actually meets first: some entries were pushed and nobody reported,
       others were never pushed at all. Both marks are on screen at once, so the footer
       has to account for both -- "every depth reads —" is false the moment one row is
       blank, and the sentence that says what a blank means may not be gated behind a
       bar that no producer can draw yet. Seen on the live stand 2026-09-08: 3 rows
       dashed, 4 blank, no legend. */
    vi.spyOn(api, 'getKnowledgeAccess').mockResolvedValue(response({
      items: [
        entry({ fqn: 'p-1::pushed', title: 'Pushed once', access_count: 9, tool_count: 2, hook_count: 7 }),
        entry({ fqn: 'p-1::pulled', title: 'Only ever pulled', access_count: 4, tool_count: 4, hook_count: 0 }),
      ],
      vanished_count: 0,
      vanished_access_count: 0,
      frozen_days: 0,
      days_with_lost_events: 0,
      reports_since: REPORTS_SINCE,
    }))

    renderPanel()
    await expand()

    const note = await screen.findByTestId('delivery-channels-note')
    expect(note.textContent).toContain('every pushed entry reads')
    expect(note.textContent).not.toContain('every depth reads')
    // Exactly one row can carry a dash; the other has no question to answer.
    expect(screen.getAllByText('—')).toHaveLength(1)
    expect(
      screen.getByText(/only ever asked for, never pushed/i),
    ).toBeInTheDocument()
  })

  it('shows a disagreement between client and server rather than clamping it', async () => {
    /* Clients reporting more renders than the server recorded pushes means one of the
       two instruments is wrong. Hiding the excess would leave the reader with a full
       bar and no reason to doubt it. */
    vi.spyOn(api, 'getKnowledgeAccess').mockResolvedValue(response({
      items: [
        entry({ access_count: 4, tool_count: 0, hook_count: 4, shown_named: 7 }),
      ],
      vanished_count: 0,
      vanished_access_count: 0,
      frozen_days: 0,
      days_with_lost_events: 0,
      reports_since: REPORTS_SINCE,
    }))

    renderPanel()
    await expand()

    const bar = await screen.findByRole('img')
    expect(bar.getAttribute('aria-label')).toContain(
      'Clients reported 7 renders against 4 pushes they could report on',
    )
  })

  it('does not call a delivery unreported when no client could have reported it', async () => {
    /* The founding defect, measured on the live install 2026-09-09: 6 140 rows, a
       residual of 46 365, and 100 % of it from days older than the first render
       report. Every unit read as a lost report and not one was.

       A row entirely in that state must still refuse to draw a proportion — there is
       nothing to divide — but it may not blame a client that did not exist, so the
       assertion is on WHAT the em dash says, not merely that it is there. */
    vi.spyOn(api, 'getKnowledgeAccess').mockResolvedValue(response({
      items: [
        entry({
          access_count: 11,
          tool_count: 2,
          hook_count: 9,
          unreportable_hook_count: 9,
        }),
      ],
      vanished_count: 0,
      vanished_access_count: 0,
      frozen_days: 0,
      days_with_lost_events: 0,
      reports_since: REPORTS_SINCE,
    }))

    renderPanel()
    await expand()

    const cell = await screen.findByText('\u2014')
    const title = cell.getAttribute('title') ?? ''
    expect(title).toContain('predates the first render report')
    expect(title).not.toContain('unreported')
    expect(screen.queryByRole('img')).toBeNull()

    const note = screen.getByTestId('delivery-channels-note')
    expect(note.textContent).toContain('All 9 predate')
    expect(note.textContent).not.toContain('are unreported')
  })

  it('divides by what could be reported, not by every push', async () => {
    /* The denominator half of the same defect. 20 pushed, 12 of them before any
       client could report, 5 accounted for — so 3 are genuinely missing, not 8.
       Dividing by `hook_count` would put a 5/20 bar next to "15 unreported" and read
       three quarters empty on an install where nothing is wrong.

       This is also the positive control the historical row above cannot be: a real
       gap survives the fix and is still reported as one. */
    vi.spyOn(api, 'getKnowledgeAccess').mockResolvedValue(response({
      items: [
        entry({
          access_count: 22,
          tool_count: 2,
          hook_count: 20,
          unreportable_hook_count: 12,
          shown_whole: 1,
          shown_quoted: 1,
          shown_named: 3,
        }),
      ],
      vanished_count: 0,
      vanished_access_count: 0,
      frozen_days: 0,
      days_with_lost_events: 0,
      reports_since: REPORTS_SINCE,
    }))

    renderPanel()
    await expand()

    const bar = await screen.findByRole('img')
    const label = bar.getAttribute('aria-label') ?? ''
    expect(label).toContain('1 whole, 1 quoted, 3 named')
    expect(label).toContain('3 unreported')
    expect(label).not.toContain('15 unreported')
    expect(label).toContain('A further 12 predate the first render report')

    const note = screen.getByTestId('delivery-channels-note')
    expect(note.textContent).toContain('accounted for 5 of the 8 pushes')
    expect(note.textContent).toContain('the remaining 3 are unreported')
    expect(note.textContent).toContain('A further 12 predate')
  })

  it('says WHICH kind of unreportable a delivery met, when the client never spoke', async () => {
    /* The last hop of `silent_client_hook_count`. A field that reaches the browser and
       is never rendered is a field that did not arrive, so the five-hop gate ends here.

       The watermark answers "these deliveries predate any report". It cannot answer
       "this client never spoke", because ONE session reporting makes every other
       session's deliveries look accountable -- measured on the live install 2026-09-09,
       443 of 921 deliveries on one day, 0 of 689 on the next.

       12 unreportable of which 5 are silent leaves 7 that genuinely predate, and both
       halves have to be named: they have different owners -- the watermark is history,
       a silent client is a reporter to go and look at. */
    vi.spyOn(api, 'getKnowledgeAccess').mockResolvedValue(response({
      items: [
        entry({
          access_count: 22,
          tool_count: 2,
          hook_count: 20,
          unreportable_hook_count: 12,
          silent_client_hook_count: 5,
          shown_whole: 1,
          shown_quoted: 1,
          shown_named: 3,
        }),
      ],
      reports_since: REPORTS_SINCE,
    }))

    renderPanel()
    await expand()

    const bar = await screen.findByRole('img')
    const label = bar.getAttribute('aria-label') ?? ''
    expect(label).toContain('5 went to a session that reported nothing at all that day')
    expect(label).toContain('A further 7 predate the first render report')
    expect(label).not.toContain('A further 12 predate')
  })

  it('stays quiet about silence when every delivering client spoke', async () => {
    /* The control, and the whole reason the assertion above means something: on the
       SAME counts with the silent bucket empty, the sentence must be absent and the
       predating count must go back to all 12. Without it a panel that printed the
       silence sentence unconditionally would pass the test above. */
    vi.spyOn(api, 'getKnowledgeAccess').mockResolvedValue(response({
      items: [
        entry({
          access_count: 22,
          tool_count: 2,
          hook_count: 20,
          unreportable_hook_count: 12,
          silent_client_hook_count: 0,
          shown_whole: 1,
          shown_quoted: 1,
          shown_named: 3,
        }),
      ],
      reports_since: REPORTS_SINCE,
    }))

    renderPanel()
    await expand()

    const bar = await screen.findByRole('img')
    const label = bar.getAttribute('aria-label') ?? ''
    expect(label).not.toContain('reported nothing at all that day')
    expect(label).toContain('A further 12 predate the first render report')
  })

  describe('no client on this installation has ever reported', () => {
    /**
     * The state every install starts in, and the state this one was in when the panel
     * shipped: measured on the live stack 2026-09-09, the reporting watermark was NULL
     * for all three companies, 46 365 deliveries were recorded, and every row read —.
     *
     * The counts are IDENTICAL to the loss case above — every push unreportable, the
     * residual zero — so nothing in `items` can tell the two apart. That is the whole
     * reason `reports_since` crosses five hops: without it a tenant whose reports are
     * all being lost renders exactly like a tenant that has no reporting client yet,
     * and the sickest install reads as the healthiest.
     */
    function neverReported(over: Partial<KnowledgeAccessItem> = {}) {
      vi.spyOn(api, 'getKnowledgeAccess').mockResolvedValue(response({
        items: [
          entry({
            access_count: 11,
            tool_count: 2,
            hook_count: 9,
            unreportable_hook_count: 9,
            ...over,
          }),
        ],
        vanished_count: 0,
        vanished_access_count: 0,
        frozen_days: 0,
        days_with_lost_events: 0,
        reports_since: null,
      }))
    }

    it('does not tell the row it predates a report that never happened', async () => {
      neverReported()

      renderPanel()
      await expand()

      const cell = await screen.findByText('\u2014')
      const title = cell.getAttribute('title') ?? ''
      expect(title).toContain('never')
      expect(title).not.toContain('predate')
      expect(title).not.toContain('unreported')
      expect(screen.queryByRole('img')).toBeNull()
    })

    it('says the reporting channel has never spoken, not that it is quiet', async () => {
      neverReported()

      renderPanel()
      await expand()

      const note = await screen.findByTestId('delivery-channels-note')
      expect(note.textContent).toContain('never')
      // "predate the first render report" is the sentence this state must not print:
      // there is no first render report for anything to predate.
      expect(note.textContent).not.toContain('predate')
      expect(note.textContent).not.toContain('are unreported')
      // The numbers are still the ones that were sent, so this cannot pass on a panel
      // that prints the sentence and drops the counts.
      expect(note.textContent).toContain('9 went out through the Read hook')
    })

    it('control: the same counts under a watermark do say "predate"', async () => {
      /* Without this the two tests above pass on a panel that has simply stopped saying
         "predate" anywhere — a different defect wearing the same green. The ONLY thing
         that differs from `neverReported()` is the watermark. */
      vi.spyOn(api, 'getKnowledgeAccess').mockResolvedValue(response({
        items: [
          entry({
            access_count: 11,
            tool_count: 2,
            hook_count: 9,
            unreportable_hook_count: 9,
          }),
        ],
        vanished_count: 0,
        vanished_access_count: 0,
        frozen_days: 0,
        days_with_lost_events: 0,
        reports_since: REPORTS_SINCE,
      }))

      renderPanel()
      await expand()

      const note = await screen.findByTestId('delivery-channels-note')
      expect(note.textContent).toContain('predate')
    })
  })

  it('the footer shows a disagreement rather than a negative remainder', async () => {
    /* The row has said this since it shipped; the footer computed
       `reportableTotal - reportedTotal` under a branch that assumed the subtraction was
       positive, so a client reporting more renders than the server recorded pushes
       printed "the remaining -3 are unreported" — a negative count of deliveries. */
    vi.spyOn(api, 'getKnowledgeAccess').mockResolvedValue(response({
      items: [
        entry({ access_count: 4, tool_count: 0, hook_count: 4, shown_named: 7 }),
      ],
      vanished_count: 0,
      vanished_access_count: 0,
      frozen_days: 0,
      days_with_lost_events: 0,
      reports_since: REPORTS_SINCE,
    }))

    renderPanel()
    await expand()

    const note = await screen.findByTestId('delivery-channels-note')
    expect(note.textContent).toContain(
      'Clients reported 7 renders against the 4 pushes they could report on',
    )
    expect(note.textContent).toContain('do not agree')
    expect(note.textContent).not.toContain('-3')
  })

  it('says a shallow "whole" is contention over a file, not a verdict on the entry', async () => {
    /* The tier is decided at DELIVERY time by how many other entries matched the same
       file — measured 2026-09-09 across every anchor in this project: five or fewer
       competitors and the body arrives whole on 100 % of anchors, ten or more and on
       0 %, at any size under the ceiling. A `whole` of zero beside three other swatches
       reads as a judgement on these entries, and it is not one. The caveat sits next to
       the swatch rather than in a report, which is where a blind spot has to be to be
       read at all. */
    vi.spyOn(api, 'getKnowledgeAccess').mockResolvedValue(response({
      items: [
        entry({
          access_count: 24,
          tool_count: 4,
          hook_count: 20,
          shown_whole: 0,
          shown_quoted: 3,
          shown_named: 9,
        }),
      ],
      vanished_count: 0,
      vanished_access_count: 0,
      frozen_days: 0,
      days_with_lost_events: 0,
      reports_since: REPORTS_SINCE,
    }))

    renderPanel()
    await expand()

    const caveat = await screen.findByTestId('whole-tier-caveat')
    expect(caveat.textContent).toContain('matched the same file')
    expect(caveat.textContent).toContain('not a verdict')
  })
})
