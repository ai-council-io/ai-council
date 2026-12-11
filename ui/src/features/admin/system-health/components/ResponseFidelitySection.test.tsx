import { describe, expect, it, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { ResponseFidelitySection } from './ResponseFidelitySection'
import type { ResponseFidelityReport } from '../api/use-response-fidelity'

// The hook is the seam: these tests are about what the section SAYS for a given
// report, not about fetching.
//
// `vi.hoisted` is load-bearing: `vi.mock` is hoisted above every `const` in the
// module, so a plain `const mockQuery = vi.fn()` is still in the temporal dead
// zone when the factory runs. The first version of this file did that, and every
// case fell through to the REAL hook and died on a missing QueryClientProvider.
const { mockQuery } = vi.hoisted(() => ({ mockQuery: vi.fn() }))

vi.mock('../api/use-response-fidelity', () => ({
  useResponseFidelity: () => mockQuery(),
}))

function report(over: Partial<ResponseFidelityReport> = {}): ResponseFidelityReport {
  return {
    routes_watched: 127,
    routes_observable: 67,
    routes_observed: 0,
    routes_with_drops: 0,
    responses_observed: 0,
    since_process_start: true,
    routes: [],
    ...over,
  }
}

beforeEach(() => {
  mockQuery.mockReset()
})

describe('ResponseFidelitySection', () => {
  it('says nothing has been inspected rather than reporting clean', () => {
    // The load-bearing case. Zero drops over zero responses must not render as
    // health — that is the exact inversion the section exists to prevent.
    mockQuery.mockReturnValue({ data: report(), isError: false })
    render(<ResponseFidelitySection />)

    expect(screen.getByText(/does not know anything/i)).toBeInTheDocument()
    expect(screen.getByText(/○ unmeasured/)).toBeInTheDocument()
    expect(screen.queryByText(/no dropped keys observed/i)).not.toBeInTheDocument()
  })

  it('renders an em dash for responses when the denominator is empty', () => {
    mockQuery.mockReturnValue({ data: report(), isError: false })
    render(<ResponseFidelitySection />)

    // "responses —", never "responses 0".
    expect(screen.getByText('—')).toBeInTheDocument()
  })

  it('reports clean only alongside what it did NOT cover', () => {
    mockQuery.mockReturnValue({
      data: report({ routes_observed: 12, responses_observed: 340 }),
      isError: false,
    })
    render(<ResponseFidelitySection />)

    expect(screen.getByText(/no dropped keys observed/i)).toBeInTheDocument()
    // 67 that CAN report - 12 observed = 55 the sentence does not cover. The
    // denominator is the observable population, never the watched one: 60 of the
    // 127 return a model and can never report at all.
    expect(screen.getByText('55')).toBeInTheDocument()
    expect(screen.getByText(/can never report/i)).toBeInTheDocument()
  })

  it('names the dropped key, not just a count', () => {
    mockQuery.mockReturnValue({
      data: report({
        routes_observed: 2,
        routes_with_drops: 1,
        responses_observed: 9,
        routes: [
          {
            path: '/api/v1/knowledge',
            declared_fields: 4,
            observed: 9,
            dropped_responses: 3,
            dropped_keys: ['has_more'],
            deliberate_keys: [],
          },
        ],
      }),
      isError: false,
    })
    render(<ResponseFidelitySection />)

    expect(screen.getByText('has_more')).toBeInTheDocument()
    expect(screen.getByText('/api/v1/knowledge')).toBeInTheDocument()
    expect(screen.getByText('3/9')).toBeInTheDocument()
  })

  // A settled drop is the one row that must appear WITHOUT turning the section
  // red. Rendered nowhere, the decision would be invisible on the only page
  // that reports this class of loss; rendered as a drop, it would sit in the
  // same column as a real one and nobody could tell the rows apart.
  it('shows a deliberate drop without counting it as a loss', () => {
    mockQuery.mockReturnValue({
      data: report({
        routes_observed: 1,
        routes_with_drops: 0,
        responses_observed: 4,
        routes: [
          {
            path: '/api/v1/projects/{project_id}/entity-context/{fqn:path}',
            declared_fields: 12,
            observed: 4,
            dropped_responses: 0,
            dropped_keys: [],
            deliberate_keys: ['end_line', 'file_path', 'start_line'],
          },
        ],
      }),
      isError: false,
    })
    render(<ResponseFidelitySection />)

    expect(screen.getByText(/dropped on purpose/i)).toBeInTheDocument()
    expect(screen.getByText('file_path')).toBeInTheDocument()
    // The verdict line stays clean: the whole point of the separation.
    expect(screen.getByText(/no drops seen/i)).toBeInTheDocument()
    expect(screen.queryByText(/dropping keys/i)).not.toBeInTheDocument()
  })

  it('reports a failed read as unknown, not as no drops', () => {
    mockQuery.mockReturnValue({ data: undefined, isError: true })
    render(<ResponseFidelitySection />)

    expect(screen.getByText(/could not be read/i)).toBeInTheDocument()
    expect(screen.getByText(/not that there is none/i)).toBeInTheDocument()
  })
})

describe('the caveats keep pace with the detector they describe', () => {
  // Written after the panel was caught asserting the opposite of the code.
  //
  // On 2026-09-01 the detector learned to watch a `list[Item]` response model
  // element by element. The backend moved (128 -> 130 wrapped routes), its
  // docstring moved, its Python tests moved — and this section went on telling
  // every reader that `/projects/{id}/fitness` and `/projects/{id}/patterns`
  // were "not watched at all, and that is a real hole". Numbers on the same
  // screen said 130. Nothing was red, because no test read this prose.
  //
  // These two cases are the cheap guard that would have caught it. They are
  // deliberately NOT a transcription of the paragraph: they pin the CLAIM
  // (which routes are covered) rather than its wording, so the text can be
  // rewritten freely and only a contradiction fails.

  it('never tells the reader a route is outside the detector entirely', () => {
    mockQuery.mockReturnValue({
      data: report({ routes_watched: 130, routes_observable: 69 }),
      isError: false,
    })
    render(<ResponseFidelitySection />)

    expect(screen.queryByText(/not watched at all/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/real hole/i)).not.toBeInTheDocument()
  })

  it('names the blind spot it actually has — an empty list carries no evidence', () => {
    // Replacing a stale caveat with none would be the same defect politely:
    // the limit did not disappear, it MOVED. A `list[Item]` route is watched
    // now, but a response of `[]` has nothing to compare and is not counted —
    // so such a route can stay `unmeasured` forever while looking clean.
    // Measured on the live install the day this shipped: `/patterns` answers
    // `[]` on 20 of 20 projects.
    mockQuery.mockReturnValue({
      data: report({ routes_watched: 130, routes_observable: 69 }),
      isError: false,
    })
    render(<ResponseFidelitySection />)

    expect(screen.getByText(/empty list/i)).toBeInTheDocument()
  })
})

describe('a detector that watches nothing is not a quiet one', () => {
  // Found by the tri-state convention's own grep-signature, on this file.
  //
  // `unmeasured` was chosen by `responses_observed === 0` alone, and its
  // sentence reads "The detector is watching {routes_watched} routes and none
  // of them has answered a request". At routes_watched === 0 that renders
  // "watching 0 routes, none answered" — attributing the silence to ABSENT
  // TRAFFIC when the truth may be that the detector installed nothing.
  //
  // Both roads to zero are named in the module itself: the walk collapsing
  // (its docstring: a reader of `app.routes` alone "reports '0 routes watched'
  // and looks like a healthy install of a mechanism that is doing nothing at
  // all"), and `create_app` never calling the installer — the route reads
  // `getattr(app.state, "response_fidelity_routes", 0)` and answers 0 in
  // silence. So the panel reproduced, one layer up, the exact
  // indistinguishability the module exists to remove.

  it('says the detector is not installed rather than that nobody called it', () => {
    mockQuery.mockReturnValue({
      data: report({ routes_watched: 0, routes_observable: 0 }),
      isError: false,
    })
    render(<ResponseFidelitySection />)

    expect(screen.getByText(/not installed/i)).toBeInTheDocument()
    // The load-bearing half: it must NOT claim traffic is the reason.
    expect(
      screen.queryByText(/none of them has answered a request/i),
    ).not.toBeInTheDocument()
  })

  it('still reads a watched-but-quiet detector as quiet — the positive control', () => {
    // Without this, a component that shouted "not installed" at every empty
    // report would satisfy the case above while destroying the state the
    // section was built for. The two zeros differ only in `routes_watched`.
    mockQuery.mockReturnValue({
      data: report({ routes_watched: 130, routes_observable: 69 }),
      isError: false,
    })
    render(<ResponseFidelitySection />)

    expect(
      screen.getByText(/none of them has answered a request/i),
    ).toBeInTheDocument()
    expect(screen.queryByText(/not installed/i)).not.toBeInTheDocument()
  })
})
