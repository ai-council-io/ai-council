/**
 * A hole in the feed is shown WHERE it happened, and never counted as an event.
 *
 * This is the surface where loss is least visible: the reader is looking AT the
 * events rather than at a number over them, so a sequence with a hole reads exactly
 * like a session that paused. A total in a corner cannot say where it paused — which
 * is why the wire carries intervals — and the empty state must not report our own
 * failure to receive as a fact about the session (AF-371).
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import type { ReactElement } from 'react'
import { MemoryRouter, useLocation } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { TimelineView } from './McpLivePage'

vi.mock('../api/telemetryApi', () => ({
  getActiveSessions: vi.fn(),
  getSessionTimeline: vi.fn(),
}))

const { getSessionTimeline } = await import('../api/telemetryApi')

function CurrentPath() {
  return <output aria-label="Current path">{useLocation().pathname}</output>
}

function wrap(ui: ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={['/telemetry']}>
        {ui}
        <CurrentPath />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

const ENTRY = {
  at: 1_787_000_200,
  kind: 'tool_call',
  label: 'search_code',
  duration_ms: 42,
  success: true,
  attributes: {},
}

const GAP = {
  first_at: 1_787_000_100,
  last_at: 1_787_000_150,
  event_count: 9,
  reason: 'queue_full',
}

function respond(over: Record<string, unknown> = {}) {
  // Every key the route answers with, because the feed now arrives whole: rows, gaps, the
  // names their addresses stand for, and what could not be named. A fixture missing one of
  // them would be testing a shape the server does not produce.
  vi.mocked(getSessionTimeline).mockResolvedValue({
    session_id: 's-1',
    entries: [ENTRY],
    gaps: [],
    names: [],
    vanished: [],
    unresolvable_kind: [],
    withheld: [],
    ...over,
  } as Awaited<ReturnType<typeof getSessionTimeline>>)
}

describe('TimelineView — where the feed went quiet', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('places the gap in the feed, before the entry it precedes', async () => {
    respond({ gaps: [GAP] })
    wrap(<TimelineView sessionId="s-1" onBack={vi.fn()} />)

    await waitFor(() => {
      expect(screen.getByTestId('timeline-gap')).toBeInTheDocument()
    })
    // Position is the point. Sorting by time is what turns a count into a place,
    // and a gap rendered after everything would say only "at some point".
    const rendered = screen.getByTestId('timeline-gap').parentElement!
    const order = Array.from(rendered.children)
    expect(order[0]).toHaveAttribute('data-testid', 'timeline-gap')
    expect(order[1]).toHaveTextContent('search_code')
  })

  it('names the count and the reason, and spans an interval', async () => {
    respond({ gaps: [GAP] })
    wrap(<TimelineView sessionId="s-1" onBack={vi.fn()} />)

    const gap = await screen.findByTestId('timeline-gap')
    expect(gap).toHaveTextContent('9 events never arrived')
    // "the queue overflowed" and "the flush failed" are different stories for
    // whoever has to act on the hole.
    expect(gap).toHaveTextContent('queue_full')
    expect(gap).toHaveTextContent('–')
  })

  it('agrees with itself when exactly one event was lost', async () => {
    respond({ gaps: [{ ...GAP, event_count: 1 }] })
    wrap(<TimelineView sessionId="s-1" onBack={vi.fn()} />)

    // A gap of one is ordinary at the edge of a flush, and "1 events never
    // arrived" was on screen live before this test existed. The singular path
    // is the one nobody looks at.
    const gap = await screen.findByTestId('timeline-gap')
    expect(gap).toHaveTextContent('1 event never arrived')
    expect(gap).not.toHaveTextContent('1 events')
  })

  it('does not tell an empty session it did nothing when events were lost', async () => {
    respond({ entries: [], gaps: [GAP] })
    wrap(<TimelineView sessionId="s-1" onBack={vi.fn()} />)

    await waitFor(() => {
      expect(screen.getByTestId('timeline-gap')).toBeInTheDocument()
    })
    // "This session has no recorded events" is a claim about the SESSION. Under a
    // known gap it is our own inability wearing the clothes of an observation —
    // the inversion the weekly report carried until this block.
    expect(screen.queryByText('No events yet')).toBeNull()
  })

  it('control: with nothing lost the empty state still speaks', async () => {
    respond({ entries: [], gaps: [] })
    wrap(<TimelineView sessionId="s-1" onBack={vi.fn()} />)

    expect(await screen.findByText('No events yet')).toBeInTheDocument()
  })

  it('control: a clean session shows no gap row at all', async () => {
    respond()
    wrap(<TimelineView sessionId="s-1" onBack={vi.fn()} />)

    await screen.findByText('search_code')
    expect(screen.queryByTestId('timeline-gap')).toBeNull()
  })
})

/**
 * Scene 8 of the product's own story is the difference between what arrived UNASKED and what
 * the agent fetched, and until now the feed could show only half of it.
 *
 * A recall was invisible: the hint goes to the model's context, the client prints it to nobody,
 * and no row was ever written. And knowledge the agent pulled through MCP was invisible too —
 * the timeline query did not select the column — so a background session, which runs no hooks
 * at all, showed tool calls and no knowledge whatsoever.
 *
 * Both halves are read by a person, so both are tested by what that person can READ off the
 * row, never by a field name.
 */
describe('TimelineView — what arrived unasked against what the agent fetched', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  const RECALL = {
    at: 1_787_000_300,
    kind: 'hook_event',
    label: 'knowledge_recalled',
    duration_ms: 0,
    success: true,
    attributes: {
      project_id: 'p-1',
      recalled: 'a1000000::knowledge/decision/habc123',
      uses: '7',
      hints: '1',
    },
  }

  it('says a recollection was offered, in words rather than as an event name', async () => {
    respond({ entries: [RECALL] })
    wrap(<TimelineView sessionId="s-1" onBack={vi.fn()} />)

    await waitFor(() => {
      expect(screen.getByText('Recollection offered')).toBeInTheDocument()
    })
    // The raw name is what the row used to show, and it tells an operator nothing.
    expect(screen.queryByText('knowledge_recalled')).not.toBeInTheDocument()
  })

  it('says how often the agent had used the word, and that the word is not recorded', async () => {
    respond({ entries: [RECALL] })
    wrap(<TimelineView sessionId="s-1" onBack={vi.fn()} />)

    const detail = await screen.findByText(/had used the word 7 times/)
    // Both caveats travel WITH the claim: a reader who is not told the word stays in the hook
    // reads the row as missing data, and one who is not told the difference between offered and
    // read takes the row for evidence the agent knows the entry.
    expect(detail).toHaveTextContent('not the same as read')
    expect(detail).toHaveTextContent('word itself stays in the hook')
  })

  it('shows the recalled entry by its address, with the project prefix dropped', async () => {
    respond({ entries: [RECALL] })
    wrap(<TimelineView sessionId="s-1" onBack={vi.fn()} />)

    await waitFor(() => {
      expect(screen.getByText('knowledge/decision/habc123')).toBeInTheDocument()
    })
    // The address is a hashed tail by the time it reaches here, and no `uses: 7` pair is
    // printed beside the sentence that already says it.
    expect(screen.queryByText(/uses: 7/)).not.toBeInTheDocument()
  })

  it('agrees in number when more than one recollection went out', async () => {
    respond({
      entries: [{ ...RECALL, attributes: { ...RECALL.attributes, hints: '2' } }],
    })
    wrap(<TimelineView sessionId="s-1" onBack={vi.fn()} />)

    // `1 recollections offered` is how the singular defect reads on screen, and the gap row
    // above carries a comment about having shipped exactly that once.
    await waitFor(() => {
      expect(screen.getByText('2 recollections offered')).toBeInTheDocument()
    })
  })

  it('shows the entries a tool call named, under the call that named them', async () => {
    respond({
      entries: [
        {
          at: 1_787_000_400,
          kind: 'tool_call',
          label: 'get_knowledge',
          duration_ms: 12,
          success: true,
          attributes: { knowledge_named: 'a1000000::knowledge/note/hdead01,a1000000::knowledge/note/hbeef02' },
          address_keys: ['knowledge_named'],
        },
      ],
    })
    wrap(<TimelineView sessionId="s-1" onBack={vi.fn()} />)

    await waitFor(() => {
      expect(screen.getByText('knowledge/note/hdead01')).toBeInTheDocument()
    })
    expect(screen.getByText('knowledge/note/hbeef02')).toBeInTheDocument()
    // "Named", not "read": `get_knowledge` hands a body over and `list_knowledge` only names
    // entries, and the one word on this row has to be true of both.
    expect(screen.getByText(/Named/)).toBeInTheDocument()
    expect(screen.queryByText(/knowledge_named:/)).not.toBeInTheDocument()
  })

  it('leaves a call that named nothing exactly as it was', async () => {
    // The control. Every assertion above would also pass on a row that prints its attributes
    // raw, if the attribute were simply absent — so one row without the key must stay plain.
    respond({ entries: [ENTRY] })
    wrap(<TimelineView sessionId="s-1" onBack={vi.fn()} />)

    await waitFor(() => {
      expect(screen.getByText('search_code')).toBeInTheDocument()
    })
    expect(screen.queryByText(/Named/)).not.toBeInTheDocument()
  })
})


/**
 * The feed says WHICH entry was recalled or named, not its digest (ADR-205).
 *
 * Telemetry may not keep a title, so the rows carried `knowledge/note/h34e5c…` — true,
 * unreadable, and indistinguishable between two entries of the same type to anyone reading the
 * page. The names come from rag-service, which hashes the project's own entries and matches.
 *
 * Three states, and the two that are NOT a title matter as much as the one that is: an address
 * the resolver says is gone is reported as gone, and an address it does not resolve prints as
 * an address with nothing added — because "no longer in the base" is a claim about the world
 * and the access panel has already made it falsely for 12 live rules.
 */
const PROJECT = 'a1000000-0000-4000-8000-000000000001'
const NOTE = `${PROJECT}::knowledge/note/h34e5c088f7b235d1`
const RULE = `${PROJECT}::convention/h5c619baaf8e019c3`
const HELD = `${PROJECT}::knowledge/note/habcdef0123456789`
const GONE = `${PROJECT}::knowledge/decision/hdeadbeefdeadbeef`
const FOREIGN = `${PROJECT}::file/ai-council/ui/src/App.tsx`

/** The name half of the feed's answer — what rag-service resolved for these rows. */
function names(over: Record<string, unknown> = {}) {
  return {
    names: [
      {
        address: NOTE,
        fqn: `${PROJECT}::knowledge/note/realm-keys`,
        title: 'Realm keys: how the key manager picks the signing key',
        type: 'note',
        kind: 'knowledge',
      },
    ],
    vanished: [],
    unresolvable_kind: [],
    withheld: [],
    ...over,
  }
}

const RECALL_ROW = {
  at: 1_787_000_300,
  kind: 'hook_event',
  label: 'knowledge_recalled',
  duration_ms: 0,
  success: true,
  attributes: { uses: '13', hints: '1', recalled: NOTE, project_id: PROJECT },
  // What `get_session_timeline` says about this row: `identifier_keys_for('knowledge_recalled')`
  // declares `recalled`, and only the keys the payload actually carries are named.
  address_keys: ['recalled'],
}

const NAMED_ROW = {
  at: 1_787_000_400,
  kind: 'tool_call',
  label: 'get_knowledge',
  duration_ms: 12,
  success: true,
  attributes: { knowledge_named: NOTE },
  address_keys: ['knowledge_named'],
}

describe('TimelineView — what the addresses in a row name', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('shows the recalled entry by name instead of its digest', async () => {
    respond({ entries: [RECALL_ROW], ...names() })

    wrap(<TimelineView sessionId="s-1" onBack={() => {}} />)

    expect(await screen.findByText(/Realm keys/)).toBeInTheDocument()
    await waitFor(() =>
      expect(screen.queryByText(/h34e5c088f7b235d1/)).not.toBeInTheDocument(),
    )
  })

  it('names what a tool call fetched, under the call that fetched it', async () => {
    respond({ entries: [NAMED_ROW], ...names() })

    wrap(<TimelineView sessionId="s-1" onBack={() => {}} />)

    expect(await screen.findByText(/Named/)).toBeInTheDocument()
    expect(await screen.findByText(/Realm keys/)).toBeInTheDocument()
  })

  it('takes one request for the whole feed — rows and names together', async () => {
    /* The architecture this pins: the page asks ONCE. While the join was assembled here it
       took a second request (chunked, one per project), and a reader watched the feed redraw
       itself when the answers landed — on the largest session, about twenty seconds later. */
    respond({ entries: [RECALL_ROW, NAMED_ROW, { ...NAMED_ROW, at: 1_787_000_500 }], ...names() })

    wrap(<TimelineView sessionId="s-1" onBack={() => {}} />)

    // Three rows name the same entry, so the title is on screen three times — which is
    // itself the point: one answer served every row, with no request per row or per chunk.
    expect(await screen.findAllByText(/Realm keys/)).toHaveLength(3)
    expect(getSessionTimeline).toHaveBeenCalledTimes(1)
    expect(Object.keys(await import('../api/telemetryApi'))).not.toContain(
      'resolveKnowledgeAddresses',
    )
  })

  it('says an entry is gone only when the resolver said so', async () => {
    respond({
      entries: [{ ...RECALL_ROW, attributes: { ...RECALL_ROW.attributes, recalled: GONE } }],
      ...names({ names: [], vanished: [GONE] }),
    })

    wrap(<TimelineView sessionId="s-1" onBack={() => {}} />)

    expect(await screen.findByText(/no longer in the base/)).toBeInTheDocument()
    expect(screen.getByText(/hdeadbeefdeadbeef/)).toBeInTheDocument()
  })

  it('prints an address of an unresolved kind without claiming anything about it', async () => {
    respond({
      entries: [
        { ...NAMED_ROW, attributes: { knowledge_named: `${RULE},${FOREIGN}` } },
      ],
      ...names({ names: [], unresolvable_kind: [RULE, FOREIGN] }),
    })

    wrap(<TimelineView sessionId="s-1" onBack={() => {}} />)

    expect(await screen.findByText(/h5c619baaf8e019c3/)).toBeInTheDocument()
    expect(screen.queryByText(/no longer in the base/)).not.toBeInTheDocument()
  })

  it('keeps the addresses readable when the server named nothing', async () => {
    // An answer whose name lists are empty — rag-service could not reach the graph, or the
    // project holds none of these. The row still renders its own sentence and its address:
    // a name is an improvement on this row, never a precondition for it.
    respond({ entries: [RECALL_ROW] })

    wrap(<TimelineView sessionId="s-1" onBack={() => {}} />)

    expect(await screen.findByText(/Recollection offered/)).toBeInTheDocument()
    expect(screen.getByText(/h34e5c088f7b235d1/)).toBeInTheDocument()
  })
})


/**
 * A `knowledge_delivered` row names what the hooks handed over — rules included.
 *
 * The feed decided which attributes hold addresses from a list in the component, and that list
 * had been written for the two rows that prompted it. Every delivery row (`delivered`,
 * `addressed`) and every render report (the four tiers) kept printing digests. The keys now
 * come from the row itself, so a key the vocabulary declares later arrives with the data.
 */
const DELIVERED = {
  at: 1_787_000_600,
  kind: 'hook_event',
  label: 'knowledge_delivered',
  duration_ms: 0,
  success: true,
  attributes: {
    kinds: 'convention',
    agent_id: '',
    addressed: '',
    delivered: RULE,
    candidates: '0',
    project_id: PROJECT,
    delivery_id: '2e58dca3',
  },
  address_keys: ['delivered', 'addressed'],
}

describe('TimelineView — the delivery row', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('names the rule the hooks delivered instead of printing its digest', async () => {
    respond({
      entries: [DELIVERED],
      ...names({
        names: [
          {
            address: RULE,
            fqn: `${PROJECT}::convention/knowledge-base-first`,
            title: 'Knowledge base first — never read code before reading the KB',
            type: '',
            kind: 'convention',
          },
        ],
      }),
    })

    wrap(<TimelineView sessionId="s-1" onBack={() => {}} />)

    fireEvent.click(await screen.findByRole('link', { name: /Knowledge base first/ }))
    expect(screen.getByLabelText('Current path')).toHaveTextContent(
      `/projects/${PROJECT}/conventions/knowledge-base-first`,
    )
    await waitFor(() =>
      expect(screen.queryByText(/h5c619baaf8e019c3/)).not.toBeInTheDocument(),
    )
  })

  it('opens the delivered knowledge entry in the project that owns it', async () => {
    const owner = 'a2000000-0000-4000-8000-000000000001'
    const address = `${owner}::knowledge/note/hdead01`
    respond({
      entries: [{ ...DELIVERED, attributes: { ...DELIVERED.attributes, delivered: address } }],
      ...names({ names: [{
        address,
        fqn: `${owner}::knowledge/note/abcdef0123456789`,
        title: 'Theme resources',
        type: 'note',
        kind: 'knowledge',
      }] }),
    })
    wrap(<TimelineView sessionId="s-1" onBack={() => {}} />)

    fireEvent.click(await screen.findByRole('link', { name: 'Theme resources' }))
    expect(screen.getByLabelText('Current path')).toHaveTextContent(
      `/projects/${owner}/knowledge/note/abcdef0123456789`,
    )
  })

  it('reads the names by the keys the ROW declares, not by a list of its own', async () => {
    // The server says which attributes are addresses (`address_keys`) and resolves them;
    // what this page must not do is decide for itself which keys to look at, which is how
    // `delivered` and `addressed` went unnamed for a day.
    respond({
      entries: [DELIVERED],
      ...names({
        names: [
          {
            address: RULE,
            fqn: `${PROJECT}::convention/knowledge-base-first`,
            title: 'Knowledge base first — never read code before reading the KB',
            type: '',
            kind: 'convention',
          },
        ],
      }),
    })

    wrap(<TimelineView sessionId="s-1" onBack={() => {}} />)

    expect(await screen.findByText(/Knowledge base first/)).toBeInTheDocument()
  })

  it('says what an empty agent_id means instead of printing an empty pair', async () => {
    respond({ entries: [DELIVERED], ...names({ names: [], unresolvable_kind: [RULE] }) })

    wrap(<TimelineView sessionId="s-1" onBack={() => {}} />)

    expect(await screen.findByText(/agent_id: main agent/)).toBeInTheDocument()
    // `addressed` is empty on this row and says nothing to a reader: it is not printed at all.
    expect(screen.queryByText(/addressed:/)).not.toBeInTheDocument()
  })

  it('names the entries it held back, and says in words what held back means', async () => {
    /*
      The half of a delivery the feed could not show. `candidates: 4` over two delivered
      addresses, and the other two named nowhere — an administrator could subtract but not
      ask (measured over the week to 2026-10-15: 2.40 held back per file touch, 8 475 in all).
      The bare key would also read as a claim about the entries rather than about the sending.
    */
    respond({
      entries: [
        { ...DELIVERED, attributes: { ...DELIVERED.attributes, withheld: HELD },
          address_keys: ['delivered', 'withheld'] },
      ],
      ...names({
        names: [
          {
            address: RULE,
            fqn: `${PROJECT}::convention/knowledge-base-first`,
            title: 'Knowledge base first — never read code before reading the KB',
            type: '',
            kind: 'convention',
          },
          {
            address: HELD,
            fqn: `${PROJECT}::knowledge/note/habcdef0123456789`,
            title: 'Theme resources: how ThemeResource serves static files',
            type: 'note',
            kind: 'knowledge',
          },
        ],
      }),
    })

    wrap(<TimelineView sessionId="s-1" onBack={() => {}} />)

    expect(await screen.findByText(/Theme resources/)).toBeInTheDocument()
    expect(screen.getByText(/already shown in full/i)).toBeInTheDocument()
    expect(screen.queryByText(/^withheld /)).not.toBeInTheDocument()
  })

  it('says what `addressed` means rather than printing the key beside the names', async () => {
    /*
      `addressed` is "it arrived carrying the anchor that matched", and beside Profile's own
      wording about entries the agent already holds a reader takes it for "sent as an address"
      — the opposite. The key stays on the wire; only what a person reads changes.
    */
    respond({
      entries: [
        { ...DELIVERED, attributes: { ...DELIVERED.attributes, addressed: RULE } },
      ],
      ...names({
        names: [
          {
            address: RULE,
            fqn: `${PROJECT}::convention/knowledge-base-first`,
            title: 'Knowledge base first — never read code before reading the KB',
            type: '',
            kind: 'convention',
          },
        ],
      }),
    })

    wrap(<TimelineView sessionId="s-1" onBack={() => {}} />)

    expect(await screen.findByText(/why they apply here/i)).toBeInTheDocument()
    expect(screen.queryByText(/^addressed /)).not.toBeInTheDocument()
  })

  it('shows addresses as before when the server does not say which keys hold them', async () => {
    // A server older than this amendment sends no `address_keys`. The row then prints what it
    // always printed — never a guess from a list the component kept.
    const { address_keys: _dropped, ...older } = DELIVERED
    respond({ entries: [older] })

    wrap(<TimelineView sessionId="s-1" onBack={() => {}} />)

    expect(await screen.findByText(/knowledge_delivered/)).toBeInTheDocument()
    expect(screen.getByText(/h5c619baaf8e019c3/)).toBeInTheDocument()
  })
})


/**
 * One project's refusal costs that project's names and nothing else.
 *
 * Measured 2026-10-15 on the live stand: session `760c812d` carries addresses of four
 * projects — 4 768 mentions of `a1000000`, 72 of `12e860e7`, 3 of `d6159fe6`, one of
 * `a056cbdf`, a project that has been deleted. While the join was assembled in the browser,
 * one 404 rejected the whole query and every row on the page showed a digest, including the
 * 4 768 addresses that HAD resolved.
 *
 * The decision now lives where authorisation lives: rag-service names what it can, the
 * gateway strips the names of a project this caller may not read and says why, and this page
 * renders the sentence. The three causes stay distinct because they send three different
 * people somewhere: a deleted project nobody will fix, a missing grant an administrator
 * gives, and a service that did not answer.
 */
const OTHER_PROJECT = '12e860e7-5b33-4bdf-969b-978719d3c8af'
const OTHER_NOTE = `${OTHER_PROJECT}::knowledge/note/hfeed00dfeed00dfe`

function twoProjectRow(at = 1_787_000_800) {
  return {
    at,
    kind: 'hook_event',
    label: 'knowledge_delivered',
    duration_ms: 0,
    success: true,
    attributes: { delivered: `${NOTE},${OTHER_NOTE}`, project_id: PROJECT },
    address_keys: ['delivered'],
  }
}

describe('TimelineView — when one project of a feed was not named', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('keeps the names of the projects that were named', async () => {
    respond({
      entries: [twoProjectRow()],
      ...names({
        withheld: [{ project_id: OTHER_PROJECT, reason: 'project no longer exists' }],
      }),
    })

    wrap(<TimelineView sessionId="s-1" onBack={() => {}} />)

    expect(await screen.findByText(/Realm keys/)).toBeInTheDocument()
    expect(screen.getByText(/project no longer exists/)).toBeInTheDocument()
  })

  it('says a refusal is about access when that is what it was', async () => {
    respond({
      entries: [twoProjectRow()],
      ...names({
        withheld: [
          {
            project_id: OTHER_PROJECT,
            reason: 'no access to this project — an administrator can grant it',
          },
        ],
      }),
    })

    wrap(<TimelineView sessionId="s-1" onBack={() => {}} />)

    expect(await screen.findByText(/no access to this project/)).toBeInTheDocument()
    expect(screen.queryByText(/project no longer exists/)).not.toBeInTheDocument()
  })

  it('shows both sets of names when nothing was withheld (the control)', async () => {
    respond({
      entries: [twoProjectRow()],
      ...names({
        names: [
          {
            address: NOTE,
            fqn: `${PROJECT}::knowledge/note/realm-keys`,
            title: 'Realm keys: how the key manager picks the signing key',
            type: 'note',
            kind: 'knowledge',
          },
          {
            address: OTHER_NOTE,
            fqn: `${OTHER_PROJECT}::knowledge/note/theme-resources`,
            title: 'Theme resources: how the gzip cache is filled',
            type: 'note',
            kind: 'knowledge',
          },
        ],
      }),
    })

    wrap(<TimelineView sessionId="s-1" onBack={() => {}} />)

    expect(await screen.findByText(/Realm keys/)).toBeInTheDocument()
    expect(screen.getByText(/Theme resources/)).toBeInTheDocument()
    expect(screen.queryByText(/project no longer exists/)).not.toBeInTheDocument()
  })

  it('blames the project, not the entry, when the project is the thing that is gone', async () => {
    /* A deleted project resolves no candidates, so its addresses also come back in
       `vanished`. Printing "no longer in the base" there would say the entry was deleted —
       true of the project, false of the entry, and it sends the reader to the wrong place. */
    respond({
      entries: [twoProjectRow()],
      ...names({
        vanished: [OTHER_NOTE],
        withheld: [{ project_id: OTHER_PROJECT, reason: 'project no longer exists' }],
      }),
    })

    wrap(<TimelineView sessionId="s-1" onBack={() => {}} />)

    expect(await screen.findByText(/project no longer exists/)).toBeInTheDocument()
    expect(screen.queryByText(/no longer in the base/)).not.toBeInTheDocument()
  })

  it('never shows a row waiting for its name', async () => {
    /* There is no such state any more: the names arrive with the rows. While they did not,
       a waiting row and an unresolvable one printed the same digest, and the page redrew
       itself when the second request landed. */
    respond({ entries: [twoProjectRow()], ...names() })

    wrap(<TimelineView sessionId="s-1" onBack={() => {}} />)

    expect(await screen.findByText(/Realm keys/)).toBeInTheDocument()
    expect(screen.queryByText(/looking up the name/)).not.toBeInTheDocument()
  })
})

describe('TimelineView — a feed too long to show at once', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  // `from` is where this page sits in the session's order: an earlier page carries SMALLER
  // cursors, which is what the component merges and sorts by. Two pages built at the same
  // offset would collide by key — a fixture that cannot tell pages apart proves nothing.
  function page(
    labels: string[],
    over: Record<string, unknown> = {},
    from = 100,
  ): Awaited<ReturnType<typeof getSessionTimeline>> {
    return {
      session_id: 's-1',
      entries: labels.map((label, i) => ({
        ...ENTRY,
        label,
        at: 1_787_000_000 + from + i,
        cursor: `${1_787_000_000 + from + i}000000:0:${from + i}`,
      })),
      gaps: [],
      names: [],
      vanished: [],
      unresolvable_kind: [],
      withheld: [],
      ...over,
    } as Awaited<ReturnType<typeof getSessionTimeline>>
  }

  it('opens on the END of the trail and says how much of it is on screen', async () => {
    /* A session's feed is read like a log: what happened last is what the reader opened it
       for. The count is what keeps a bounded page honest — 2 of 8 658 is not a short
       session, and nothing else on screen says so. */
    vi.mocked(getSessionTimeline).mockResolvedValue(
      page(['first_shown', 'last_shown'], {
        older_cursor: '1787000100000000:0:100',
        newer_cursor: '',
        total_entries: 8658,
      }),
    )

    wrap(<TimelineView sessionId="s-1" onBack={vi.fn()} />)

    expect(await screen.findByText('last_shown')).toBeInTheDocument()
    expect(screen.getByText(/8,?658/)).toBeInTheDocument()
    // The first call asks for no cursor at all: that is what "the end of the feed" is.
    const [, asked] = vi.mocked(getSessionTimeline).mock.calls[0]
    expect(asked?.before ?? '').toBe('')
    expect(asked?.after ?? '').toBe('')
  })

  it('loads the page before this one when the reader asks, and keeps what it had', async () => {
    vi.mocked(getSessionTimeline)
      .mockResolvedValueOnce(
        page(['recent_one', 'recent_two'], {
          older_cursor: '1787000100000000:0:100',
          total_entries: 4,
        }),
      )
      .mockResolvedValueOnce(
        page(['oldest_one', 'oldest_two'], { older_cursor: '', total_entries: 4 }, 0),
      )

    wrap(<TimelineView sessionId="s-1" onBack={vi.fn()} />)
    const earlier = await screen.findByRole('button', { name: /earlier/i })
    earlier.click()

    expect(await screen.findByText('oldest_one')).toBeInTheDocument()
    expect(screen.getByText('recent_two')).toBeInTheDocument()
    const [, asked] = vi.mocked(getSessionTimeline).mock.calls[1]
    expect(asked?.before).toBe('1787000100000000:0:100')
    await waitFor(() => {
      expect(screen.queryByRole('button', { name: /earlier/i })).not.toBeInTheDocument()
    })
  })

  it('offers nothing to load when the whole session is on screen', async () => {
    vi.mocked(getSessionTimeline).mockResolvedValue(
      page(['only_one'], { older_cursor: '', total_entries: 1 }),
    )

    wrap(<TimelineView sessionId="s-1" onBack={vi.fn()} />)

    expect(await screen.findByText('only_one')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /earlier/i })).not.toBeInTheDocument()
  })
})

describe('a completion-checkpoint row', () => {
  // The raw row is `completion_checkpoint` with `outcome: missed`; what an operator needs is
  // what was missed, what it cost, and that nothing was blocked.
  const CHECKPOINT = {
    at: 1_787_000_300,
    kind: 'hook_event',
    label: 'completion_checkpoint',
    duration_ms: 0,
    success: true,
    attributes: { project_id: 'p1', outcome: 'missed', waited_ms: '8000', curl_rc: '28' },
  }

  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('says what happened instead of printing the raw pairs', async () => {
    respond({ entries: [CHECKPOINT] })
    wrap(<TimelineView sessionId="s-1" onBack={vi.fn()} />)

    await waitFor(() => {
      expect(screen.getByText('Completion checklist missed')).toBeInTheDocument()
    })
    expect(screen.getByText(/did not answer within 8\.0 s/)).toBeInTheDocument()
    expect(screen.getByText(/Nothing was blocked, and the agent was told/)).toBeInTheDocument()
    // The raw name and the pairs the sentence already carries are not repeated beside it.
    expect(screen.queryByText('completion_checkpoint')).not.toBeInTheDocument()
    expect(screen.queryByText(/outcome: missed/)).not.toBeInTheDocument()
  })

  it('names a delivery as a delivery', async () => {
    respond({
      entries: [{ ...CHECKPOINT, attributes: { ...CHECKPOINT.attributes, outcome: 'delivered', waited_ms: '150' } }],
    })
    wrap(<TimelineView sessionId="s-1" onBack={vi.fn()} />)

    await waitFor(() => {
      expect(screen.getByText('Completion checklist delivered')).toBeInTheDocument()
    })
    expect(screen.getByText(/reached the agent in 150 ms/)).toBeInTheDocument()
  })
})

/**
 * The feed on screen belongs to the session in its header.
 *
 * `TimelineView` can be handed another session without remounting, and the rows it holds
 * ACCUMULATE — three roads write into one list. Without a reset the previous session's trail
 * stays under the new session's name, which reads as one session's history. The reset used to
 * run in an effect (lint refused that); it now runs during render, and this test holds the
 * behaviour across that change: the stale row must be gone, not merely outnumbered.
 */
describe('TimelineView — the feed belongs to its session', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  function feedFor(sessionId: string) {
    const labels = sessionId === 's-1' ? ['first-session'] : ['second-one', 'second-two']
    return {
      session_id: sessionId,
      entries: labels.map((label, i) => ({ ...ENTRY, at: ENTRY.at + i, label })),
      gaps: [],
      names: [],
      vanished: [],
      unresolvable_kind: [],
      withheld: [],
      total_entries: labels.length,
    } as Awaited<ReturnType<typeof getSessionTimeline>>
  }

  it('drops the previous session’s rows when the session changes under it', async () => {
    vi.mocked(getSessionTimeline).mockImplementation((sessionId: string) =>
      Promise.resolve(feedFor(sessionId)),
    )
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const view = (sessionId: string) => (
      <QueryClientProvider client={qc}>
        <TimelineView sessionId={sessionId} onBack={vi.fn()} />
      </QueryClientProvider>
    )

    const { rerender } = render(view('s-1'))
    await screen.findByText(/showing 1 of 1 events/i)

    rerender(view('s-2'))

    // 2 of 2, not 3 of 2: the old row must be DROPPED, not carried along under the new header.
    await screen.findByText(/showing 2 of 2 events/i)
  })
})
