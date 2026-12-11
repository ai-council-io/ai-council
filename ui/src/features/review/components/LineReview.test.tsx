import { afterEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'

import { LineReview } from './LineReview'
import type { PublishedFinding } from '../api/use-publish-review'
import type { FindingDismissal, ReviewCoverage, ReviewFinding, ReviewState } from '../api/use-review-state'
import { countBySeverity } from '../lib/feed-order'
import { reviewCheck, type ReviewCheck } from '../lib/merge-check'

/** Whoever the project chose — a fixture's input, not a default the page knows. */
const REVIEWER = 'claude-sonnet-5'

/**
 * The open review, top to bottom: the check it leads with, the findings, and how the
 * review was done. What the CHECK may claim is pinned in `lib/merge-check.test.ts`;
 * this file pins what the body DRAWS — and every absence-versus-zero distinction the
 * body owns, because a screen that renders every state prettily and folds one pair
 * is a regression nothing else would catch.
 *
 * The fixtures are shaped from `api_gateway/routes/review.py` — `rate` is
 * `float | None`, `line` is `int | None`, `severity` is a string whose empty value
 * means ungraded, `excerpt` is absent rather than empty.
 */

const HEAD = '675321f0c1d2e3f4a5b6c7d8e9f0a1b2c3d4e5f6'

function coverage(overrides: Partial<ReviewCoverage> = {}): ReviewCoverage {
  return {
    selected: 4,
    reused: 1,
    checked: 2,
    failed: 1,
    waived: 0,
    verdict: 'partial',
    reasons: {},
    rate: 0.75,
    rule_reach: null,
    unmeasurable_reason: '',
    reviewed_sha: HEAD,
    reviewer_model: REVIEWER,
    answered_by: { [REVIEWER]: 3 },
    // The three files of four not reused, and why (ADR-170) — counts that agree with the rest.
    rechecked_because: { 'no stored result for this file': 3 },
    ...overrides,
  }
}

function finding(overrides: Partial<ReviewFinding> = {}): ReviewFinding {
  return {
    rule: 'no-smart-gateway',
    judgement: 'This route composes two services.',
    places: [{ file_path: 'services/api-gateway/src/routes/x.py', line: 42 }],
    not_on_a_line_because: '',
    severity: 'high',
    category: 'architecture',
    suggestion: '',
    reasoning: '',
    fingerprint: 'f'.repeat(64),
    second_pass: 'performed',
    title: 'Route composes two services',
    excerpt: null,
    dismissal: null,
    ...overrides,
  }
}

function state(overrides: Partial<ReviewState> = {}): ReviewState {
  return {
    coverage: coverage(), unavailable_reason: '', findings: [], unmatched_dismissals: [],
    ...overrides,
  }
}

/** The check the page would lead with, computed the way the panel computes it. */
function checkOf(s: ReviewState): ReviewCheck {
  // As the panel does it: marked findings are counted apart, never graded (ADR-162).
  const open = s.findings.filter((f) => f.dismissal === null)
  return reviewCheck({
    coverage: s.coverage,
    unavailable: s.unavailable_reason,
    bySeverity: countBySeverity(open),
    headSha: HEAD,
    base: { kind: 'recorded', name: 'master' },
    mergeTarget: 'master',
    subject: '!10',
    dismissed: s.findings.length - open.length,
  })
}

function renderReview(
  s: ReviewState,
  extra: Partial<Parameters<typeof LineReview>[0]> = {},
) {
  return render(<LineReview state={s} check={checkOf(s)} {...extra} />)
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('the check leads, and it arrives with its evidence', () => {
  it('draws the headline, the sentence under it, and every condition with its state', () => {
    renderReview(state({ findings: [finding({ severity: 'critical' })] }))

    const check = screen.getByRole('region', { name: 'Review check' })
    expect(check.getAttribute('data-status')).toBe('blocked')
    expect(within(check).getByRole('heading', { name: 'Blocked by review' })).toBeInTheDocument()
    expect(within(check).getByText('1 critical problem must be fixed before merging.')).toBeInTheDocument()
    const conditions = within(check).getAllByRole('listitem')
    expect(conditions.map((c) => [c.getAttribute('data-condition'), c.getAttribute('data-state')])).toEqual([
      ['commit', 'met'],
      ['files', 'failed'],
      ['rules', 'unknown'],
      ['base', 'met'],
      ['problems', 'failed'],
    ])
  })

  it('says why a condition is not met on the screen, and keeps a met one’s note behind a hover', () => {
    renderReview(
      state({
        coverage: coverage({
          checked: 3, reused: 0, failed: 1, verdict: 'partial', reasons: { agent_run_timed_out: 1 },
          rule_reach: { with_rules: 4, without_rules: 0, unknown: 0, entity_rules_could_not_bind: 1 },
        }),
      }),
    )

    const files = document.querySelector('[data-condition="files"]') as HTMLElement
    expect(files.textContent).toContain('Not reviewed: 1 — agent run timed out.')
    const rules = document.querySelector('[data-condition="rules"]') as HTMLElement
    expect(rules.getAttribute('title')).toMatch(/1 file is new/)
    expect(rules.textContent).not.toMatch(/is new/)
  })

  it('puts what to do next at the foot of the check', () => {
    renderReview(state(), { actions: <button type="button">Review again</button> })

    const check = screen.getByRole('region', { name: 'Review check' })
    expect(within(check).getByRole('button', { name: 'Review again' })).toBeInTheDocument()
  })
})

describe('a finding reads as a problem by name, a place, the code, a fix and a reason', () => {
  it('is headed by the reviewer’s own name for the problem', () => {
    renderReview(state({ findings: [finding()] }))

    expect(screen.getByRole('heading', { name: 'Route composes two services' })).toBeInTheDocument()
    // The topic is the finding's kind and is NOT labelled a rule: `rule` is the reviewer's own
    // label, and calling it "Rule:" read as a project rule nobody had named (defect b23c7fb8).
    expect(screen.getByText('Architecture').getAttribute('title')).toBeNull()
  })

  it('names a finding stored before titles by its category — never by a sentence it made up', () => {
    renderReview(state({ findings: [finding({ title: '', category: 'project-layout' })] }))

    expect(screen.getByRole('heading', { name: 'Project layout' })).toBeInTheDocument()
    // And does not repeat the category beside a heading that already is it.
    expect(screen.getAllByText('Project layout')).toHaveLength(1)
  })

  it('counts the problems above the list', () => {
    renderReview(state({ findings: [finding(), finding({ fingerprint: 'e'.repeat(64) })] }))

    expect(screen.getByRole('heading', { name: '2 problems' })).toBeInTheDocument()
  })

  it('shows the code the finding was placed on, the quoted line marked', () => {
    renderReview(
      state({
        findings: [
          finding({
            places: [{ file_path: 'app/db.py', line: 12 }],
            excerpt: {
              start_line: 11,
              lines: [
                { text: 'def load():', added: false },
                { text: '    cursor.execute(sql)', added: true },
                { text: '    return rows', added: false },
              ],
              focus_first: 12,
              focus_last: 12,
              omitted: 0,
            },
          }),
        ],
      }),
    )

    const code = screen.getByRole('figure', { name: 'Code at app/db.py' })
    const rows = [...code.querySelectorAll<HTMLElement>('[data-line]')]
    expect(rows.map((r) => r.dataset.line)).toEqual(['11', '12', '13'])
    expect(rows.map((r) => r.dataset.focus ?? '')).toEqual(['', 'true', ''])
    expect(rows.map((r) => r.dataset.added ?? '')).toEqual(['', 'true', ''])
    expect(code.textContent).toContain('cursor.execute(sql)')
  })

  it('says how much of a long quote it left out', () => {
    renderReview(
      state({
        findings: [
          finding({
            excerpt: {
              start_line: 1, lines: [{ text: 'a()', added: true }],
              focus_first: 1, focus_last: 1, omitted: 2,
            },
          }),
        ],
      }),
    )

    expect(screen.getByText('2 more quoted lines not shown')).toBeInTheDocument()
  })

  it('shows no code at all for a finding stored without it — never other code', () => {
    renderReview(state({ findings: [finding({ excerpt: null })] }))

    expect(screen.queryByTestId('finding-code')).toBeNull()
  })

  it('marks an ungraded finding apart from a graded one', () => {
    renderReview(state({ findings: [finding({ severity: '' })] }))

    expect(screen.getByText('ungraded')).toBeInTheDocument()
    // `info` is the LOWEST grade a model can assign; ungraded is not a grade at
    // all, and folding them would bury an unjudged finding among trivia.
    expect(screen.queryByText('info')).not.toBeInTheDocument()
  })

  it('reads the feed worst first, with an ungraded finding above the minor grades', () => {
    // The input order is deliberately NOT the expected one, so a feed rendered in
    // arrival order fails here rather than passing by coincidence.
    renderReview(
      state({
        findings: [
          finding({ rule: 'r1', severity: 'info', judgement: 'an info finding' }),
          finding({ rule: 'r2', severity: '', judgement: 'an ungraded finding' }),
          finding({ rule: 'r3', severity: 'critical', judgement: 'a critical finding' }),
          finding({ rule: 'r4', severity: 'medium', judgement: 'a medium finding' }),
        ],
      }),
    )

    expect(screen.getAllByText(/^an? \w+ finding$/).map((p) => p.textContent)).toEqual([
      'a critical finding',
      'an ungraded finding',
      'a medium finding',
      'an info finding',
    ])
  })

  it('shows a place with no line as the file alone, never :0', () => {
    renderReview(state({ findings: [finding({ places: [{ file_path: 'docs/a.md', line: null }] })] }))

    expect(screen.getByText('docs/a.md')).toBeInTheDocument()
    expect(screen.queryByText(/:0/)).not.toBeInTheDocument()
  })

  it('shows the model REASON apart from what it suggests doing', () => {
    renderReview(
      state({
        findings: [
          finding({
            judgement: 'The probe fetches a user-supplied base_url with no address check.',
            suggestion: 'Route it through assert_fetchable.',
            reasoning:
              'The probe reports 200/401 precisely, which is what makes an unguarded one a working port scanner.',
          }),
        ],
      }),
    )

    // The BOUNDARY, not just the presence: one declares, the other instructs, and
    // a substring assertion cannot see a join.
    const reason = screen.getByTestId('finding-reasoning')
    expect(reason.textContent).toMatch(/working port scanner/i)
    expect(reason.textContent).not.toMatch(/assert_fetchable/)
    const fix = screen.getByTestId('finding-suggestion')
    expect(fix.textContent).toMatch(/How to fix/)
    expect(fix.textContent).toMatch(/assert_fetchable/)
  })

  it('lets a finding span its panel — nothing inside it caps the width', () => {
    // The owner's screenshot, 2026-09-24: the judgement was held to 768 px beside
    // an empty half of the panel, and a long inline path that did not fit the rest
    // of a line jumped to the next one, so the prose read as if the model had
    // broken it (0 newlines in 36 stored fields; the breaks were the layout's).
    renderReview(
      state({
        findings: [
          finding({
            judgement: 'The handler reaches the database itself.',
            suggestion: 'Move the query behind the repository.',
            reasoning: 'Every other route goes through it.',
            excerpt: {
              start_line: 1, lines: [{ text: 'cursor.execute(sql)', added: true }],
              focus_first: 1, focus_last: 1, omitted: 0,
            },
          }),
        ],
      }),
    )

    const item = screen.getByTestId('finding-suggestion').closest('li')!
    for (const part of [
      screen.getByTestId('finding-code'),
      screen.getByTestId('finding-suggestion'),
      screen.getByTestId('finding-reasoning'),
      screen.getByText('The handler reaches the database itself.'),
    ]) {
      expect(item.contains(part)).toBe(true)
    }
    // `max-w-none` is the Markdown body LIFTING the prose plugin's own cap — the
    // opposite of a cap, so it is the one width class allowed here.
    const caps = [...item.querySelectorAll<HTMLElement>('[class*="max-w-"]')].flatMap((el) =>
      [...el.classList].filter((c) => c.startsWith('max-w-') && c !== 'max-w-none'),
    )
    expect(caps).toEqual([])
  })

  it('gives the title its width on a narrow panel, moving the actions below it', () => {
    // Seen at 390 px on 2026-09-24: the header kept the title, its badge and the two
    // actions on one line, the actions would not shrink, and a Russian title was set one
    // word per line in a column 30 px wide. The header WRAPS now: the title claims a
    // width first (a flex basis), and the actions go to their own line when it is not
    // there. A class check, because jsdom has no layout — the geometry is measured in a
    // browser (scratchpad adr166-shots.cjs).
    renderReview(state({ findings: [finding()] }))

    const title = screen.getByRole('heading', { level: 4, name: 'Route composes two services' })
    const titleColumn = title.parentElement!
    const header = titleColumn.parentElement!
    const actions = header.lastElementChild as HTMLElement

    expect(header.classList).toContain('flex-wrap')
    expect([...titleColumn.classList].some((c) => c.startsWith('basis-'))).toBe(true)
    expect(actions.classList).toContain('ml-auto')
    expect(actions).not.toBe(titleColumn)
  })

  it('stays silent when the model gave no reason — the control', () => {
    renderReview(state({ findings: [finding({ reasoning: '' })] }))

    expect(screen.queryByTestId('finding-reasoning')).toBeNull()
  })

  it('draws the reviewer’s `code` as code rather than as backticks', () => {
    renderReview(state({ findings: [finding({ judgement: 'Pass `shell=True` nowhere.' })] }))

    const code = screen.getByText('shell=True')
    expect(code.tagName).toBe('CODE')
    expect(screen.queryByText(/`shell=True`/)).toBeNull()
  })

  it('says why a finding has no place in the review’s own words, never its own', () => {
    // The server's sentence for the cause (ADR-171). Until then this page printed "Lost its
    // places — the files this pointed at no longer differ from the base" for a quote the
    // placement refused, which is a cause no such finding had.
    const removed = 'the code it quotes is on the removed side, so there is no new line to comment on'
    renderReview(state({
      findings: [finding({ places: [], excerpt: null, not_on_a_line_because: removed })],
    }))

    expect(screen.getByTestId('finding-no-place')).toHaveTextContent(`Points at no line: ${removed}.`)
    expect(screen.queryByText(/no longer differ from the base/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/about the change as a whole/i)).not.toBeInTheDocument()
  })

  it('says it cannot tell why when the review sent no reason, rather than guessing one', () => {
    renderReview(state({
      findings: [finding({ places: [], excerpt: null, not_on_a_line_because: '' })],
    }))

    expect(screen.getByTestId('finding-no-place')).toHaveTextContent(
      'Points at no line, and the review did not say why.',
    )
  })

  it('copies its name, where, what and how to fix — the reviewer’s words, nothing added', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    renderReview(
      state({ findings: [finding({ suggestion: 'Call the service through its client.' })] }),
    )

    fireEvent.click(screen.getByRole('button', { name: /copy/i }))

    await waitFor(() => expect(writeText).toHaveBeenCalledOnce())
    const text = writeText.mock.calls[0][0] as string
    expect(text).toMatch(
      /^\[high\] Route composes two services — services\/api-gateway\/src\/routes\/x\.py:42/,
    )
    expect(text).toContain('This route composes two services.')
    expect(text).toContain('How to fix: Call the service through its client.')
    expect(await screen.findByText('Copied')).toBeInTheDocument()
  })

  it('marks a finding the merge request already holds, and only that one', () => {
    const held = new Map<string, PublishedFinding>([
      [
        'a'.repeat(64),
        { fingerprint: 'a'.repeat(64), provider_note_id: '33324', author_username: 'in', published_at_seconds: null },
      ],
    ])
    renderReview(
      state({
        findings: [
          finding({ fingerprint: 'a'.repeat(64), judgement: 'held one' }),
          finding({ fingerprint: 'b'.repeat(64), judgement: 'fresh one' }),
        ],
      }),
      { published: { mergeRequest: 10, held } },
    )

    const marks = screen.getAllByText('On !10')
    expect(marks).toHaveLength(1)
    expect(marks[0].closest('[data-testid="review-finding"]')?.textContent).toContain('held one')
    expect(marks[0].closest('span')?.getAttribute('title')).toBe('Published in note 33324')
  })
})

describe('a review of thousands of findings stays usable (ADR-169)', () => {
  // The ten-times load run on the stand stored 4 314 findings on one line. Drawn at once —
  // each with its Markdown and its highlighted code — they froze the renderer: the page never
  // got past "Reading the review…" and the browser's own screenshot call timed out. So the
  // lists draw a slice at a time and say how much is on screen, and the count above them is
  // still the whole review's.
  const many = (count: number, overrides: Partial<ReviewFinding> = {}) =>
    Array.from({ length: count }, (_, i) =>
      finding({ fingerprint: `${i}`.padStart(64, '0'), title: `Problem ${i}`, ...overrides }))

  it('draws the open findings a slice at a time, says so, and names the whole count', () => {
    renderReview(state({ findings: many(250) }))

    const list = screen.getByRole('region', { name: 'Findings' })
    expect(within(list).getByText('250 problems')).toBeInTheDocument()
    expect(within(list).getAllByTestId('review-finding')).toHaveLength(100)
    expect(within(list).getByText('Showing 100 of 250')).toBeInTheDocument()

    fireEvent.click(within(list).getByRole('button', { name: /show 100 more/i }))
    expect(within(list).getAllByTestId('review-finding')).toHaveLength(200)
    fireEvent.click(within(list).getByRole('button', { name: /show 50 more/i }))
    expect(within(list).getAllByTestId('review-finding')).toHaveLength(250)
    expect(within(list).queryByText(/^Showing/)).not.toBeInTheDocument()
  })

  it('draws the set-aside findings a slice at a time as well', () => {
    const dismissal = {
      fingerprint: '', dismissed_by: 'user-1', dismissed_by_name: 'a@b.c',
      dismissed_at: '2026-09-27T08:00:00+00:00', title: 'x', category: 'code', severity: 'high',
      file_path: 'a.py', line: 1,
    }
    renderReview(state({ findings: many(130, { dismissal }) }))

    const folded = screen.getByRole('region', { name: 'Not an issue' })
    expect(within(folded).getAllByTestId('review-finding')).toHaveLength(100)
    expect(within(folded).getByText('Showing 100 of 130')).toBeInTheDocument()
  })

  it('an ordinary review is drawn whole, with no slice to announce', () => {
    renderReview(state({ findings: many(3) }))

    expect(screen.getAllByTestId('review-finding')).toHaveLength(3)
    expect(screen.queryByText(/^Showing/)).not.toBeInTheDocument()
  })
})

describe('how the review was done — folded, and no absence drawn as a zero', () => {
  function details() {
    return screen.getByText(/how this review was done/i).closest('details') as HTMLDetailsElement
  }

  it('is folded: the check above already says what of it changes the answer', () => {
    renderReview(state({ coverage: coverage({ failed: 1, verdict: 'partial' }) }))

    expect(details().open).toBe(false)
  })

  it('draws an em dash for a share with no denominator, never 0%', () => {
    renderReview(
      state({
        coverage: coverage({
          // Every bucket stated, because the fixture's defaults are not zero.
          selected: 0, reused: 0, checked: 0, failed: 0, rate: null, verdict: 'covered',
        }),
      }),
    )

    expect(within(details()).getByText('—')).toBeInTheDocument()
    expect(within(details()).queryByText('0%')).not.toBeInTheDocument()
    expect(details().textContent?.replace(/\s+/g, ' ')).toContain('0 of 0 changed files reviewed')
  })

  it('renders a real rate as a percentage — the control for the dash', () => {
    renderReview(state())

    expect(within(details()).getByText('75%')).toBeInTheDocument()
  })

  it('renders a real ZERO rate as 0%, never as the dash', () => {
    // Shape taken from the first REAL review this product ran (2026-09-02).
    renderReview(state({ coverage: coverage({ selected: 2, reused: 0, checked: 0, failed: 2, rate: 0 }) }))

    expect(within(details()).getByText('0%')).toBeInTheDocument()
    expect(within(details()).queryByText('—')).not.toBeInTheDocument()
  })

  it('names the commit and the model that reviewed it', () => {
    renderReview(state())

    expect(details().textContent).toContain(`Reviewed at 675321f0 by ${REVIEWER}.`)
  })

  it('names the range a branch review judged, and the merge it was judged as (ADR-169)', () => {
    renderReview(state({
      coverage: coverage({ reviewed_from_sha: 'b4d45975aa', merged_in_sha: '4ef529ea77' }),
    }))

    expect(details().textContent).toContain(
      `Reviewed b4d45975..675321f0 by ${REVIEWER}, as merged in 4ef529ea.`,
    )
  })

  it('says which model the gateway said answered, when it is not the one signed', () => {
    // ADR-166: a gateway mapping the chosen id to another model. The row in the merge
    // check says it fails; this is where the count behind it is read.
    renderReview(state({ coverage: coverage({ answered_by: { 'qwen3-coder-plus': 3 } }) }))

    expect(details().textContent).toContain(
      `The model gateway said qwen3-coder-plus answered for 3 files, not ${REVIEWER}.`,
    )
  })

  it('says nothing more when the chosen model answered, or nobody said — the control', () => {
    const cases: Record<string, number>[] = [{ [REVIEWER]: 3 }, {}]
    for (const answered_by of cases) {
      const { unmount } = renderReview(state({ coverage: coverage({ answered_by }) }))
      expect(details().textContent).not.toContain('The model gateway said')
      unmount()
    }
  })

  it('says why the file it did not reuse was reviewed again (ADR-170)', () => {
    renderReview(state({
      coverage: coverage({
        selected: 24, reused: 23, checked: 1, failed: 0, rate: 1,
        rechecked_because: { 'a finding it raised was never confirmed by the second pass': 1 },
      }),
    }))

    expect(screen.getByTestId('review-rechecked').textContent).toBe(
      '1 file not reused: a finding it raised was never confirmed by the second pass.',
    )
  })

  it('gives each reason its own line, the commonest first — never one glued sentence', () => {
    renderReview(state({
      coverage: coverage({
        selected: 24, reused: 0, checked: 24, failed: 0, rate: 1,
        rechecked_because: {
          'a finding it raised was never confirmed by the second pass': 1,
          'no stored result for this file': 23,
        },
      }),
    }))

    expect(screen.getAllByTestId('review-rechecked').map((line) => line.textContent)).toEqual([
      '23 files not reused: no stored result for this file.',
      '1 file not reused: a finding it raised was never confirmed by the second pass.',
    ])
  })

  it('says the reason was not recorded, on a review stored before it was — never silence', () => {
    // Silence would read as "every file was reused", which the counts above deny.
    renderReview(state({ coverage: coverage({ rechecked_because: {} }) }))

    expect(screen.getByTestId('review-rechecked').textContent).toBe(
      'Why 3 files were not reused was not recorded for this review.',
    )
  })

  it('says nothing when every file was reused — the control', () => {
    renderReview(state({
      coverage: coverage({
        selected: 24, reused: 24, checked: 0, failed: 0, rate: 1, rechecked_because: {},
      }),
    }))

    expect(screen.queryByTestId('review-rechecked')).not.toBeInTheDocument()
  })

  it('says when neither was recorded, rather than naming the default model', () => {
    renderReview(state({ coverage: coverage({ reviewed_sha: '', reviewer_model: '' }) }))

    expect(details().textContent).toContain('Which commit and which model reviewed this: not recorded.')
    expect(details().textContent).not.toContain(REVIEWER)
  })

  it('reports a PARTIAL rulebook without crying wolf', () => {
    renderReview(
      state({
        coverage: coverage({
          selected: 5, checked: 5, failed: 0, rate: 1,
          rule_reach: { with_rules: 2, without_rules: 3, unknown: 0, entity_rules_could_not_bind: 0 },
        }),
      }),
    )

    expect(screen.getByText(/3 of 5 files had no rule that applies/i)).toBeInTheDocument()
  })

  it('keeps an UNREADABLE rulebook apart from an empty one', () => {
    renderReview(
      state({
        coverage: coverage({
          selected: 3, checked: 3, failed: 0, rate: 1,
          rule_reach: { with_rules: 0, without_rules: 0, unknown: 3, entity_rules_could_not_bind: 0 },
        }),
      }),
    )

    expect(screen.getByText('The rules could not be read for 3 files.')).toBeInTheDocument()
  })

  it('says one file in the singular — the live review of 2026-09-24 read "1 of 1 files are new"', () => {
    renderReview(
      state({
        coverage: coverage({
          selected: 1, checked: 1, reused: 0, failed: 0, rate: 1, verdict: 'covered',
          rule_reach: { with_rules: 1, without_rules: 0, unknown: 1, entity_rules_could_not_bind: 1 },
        }),
      }),
    )

    expect(screen.getByText(/1 of 1 file is new on this branch/)).toBeInTheDocument()
    expect(screen.getByText('The rules could not be read for 1 file.')).toBeInTheDocument()
  })

  it('does not run two notes together, and gives the fourth count its own denominator', () => {
    // FOUND BY LOOKING, on the live run of 2026-09-09 (0/3/1717, 11 unreachable).
    renderReview(
      state({
        coverage: coverage({
          selected: 1720, checked: 569, failed: 0, rate: 0.33,
          rule_reach: { with_rules: 0, without_rules: 3, unknown: 1717, entity_rules_could_not_bind: 11 },
        }),
      }),
    )

    // The check says the same thing in its own words above; this is the details' note.
    const unreadable = within(details()).getByText(/could not be read for 1717/i)
    expect(unreadable.textContent).not.toMatch(/are new on this branch/i)
    expect(within(details()).getByText(/11 of 1720 files are new on this branch/i)).toBeInTheDocument()
  })

  it('opens the underscores of a coined reason token and leaves a sentence alone', () => {
    renderReview(
      state({
        coverage: coverage({
          reasons: { agent_run_timed_out: 1, 'ReviewGroupError: examined_files missing': 1 },
        }),
      }),
    )

    const reasons = screen.getByTestId('review-reasons')
    expect(reasons.textContent).toContain('agent run timed out')
    expect(reasons.textContent).toContain('examined_files missing')
  })
})


describe('"Not an issue" — a person sets a finding aside on this change (ADR-162)', () => {
  const MARK: FindingDismissal = {
    fingerprint: 'm'.repeat(64), dismissed_by: 'u-7', dismissed_by_name: 'dev@example.com',
    dismissed_at: new Date(Date.now() - 2 * 3_600_000).toISOString(), title: '', category: '',
    severity: '', file_path: '', line: null,
  }
  const marked = finding({
    fingerprint: 'm'.repeat(64), severity: 'critical', title: 'Shell command built from input',
    dismissal: MARK,
  })
  const open = finding({ fingerprint: 'o'.repeat(64), severity: 'medium', title: 'Module at the root' })

  it('leaves the problems list, and waits folded under "Not an issue" with who set it aside', () => {
    renderReview(state({ findings: [marked, open] }), {
      marks: { viewerId: 'u-7', pending: null },
    })

    const problems = screen.getByRole('region', { name: 'Findings' })
    expect(within(problems).getByRole('heading', { name: '1 problem' })).toBeInTheDocument()
    expect(within(problems).queryByText('Shell command built from input')).toBeNull()

    const aside = screen.getByRole('region', { name: 'Not an issue' })
    const fold = aside.querySelector('details') as HTMLDetailsElement
    expect(fold.open).toBe(false)
    expect(within(aside).getByText(/Not an issue \(1\)/)).toBeInTheDocument()
    expect(within(aside).getByText('Shell command built from input')).toBeInTheDocument()
    expect(within(aside).getByText('Marked not an issue by you, 2 hours ago')).toBeInTheDocument()
    // The check the page leads with no longer counts it, and says it was set aside.
    const check = screen.getByRole('region', { name: 'Review check' })
    expect(check.getAttribute('data-status')).not.toBe('blocked')
  })

  it('offers "Not an issue" on an open finding and marks it by its fingerprint', () => {
    const onMark = vi.fn()
    renderReview(state({ findings: [open] }), { marks: { viewerId: 'u-1', pending: null, onMark } })

    fireEvent.click(screen.getByRole('button', { name: /not an issue/i }))

    expect(onMark).toHaveBeenCalledWith('o'.repeat(64))
  })

  it('has no mark or restore buttons for a viewer without the grant', () => {
    renderReview(state({ findings: [marked, open] }), { marks: { viewerId: 'u-1', pending: null } })

    expect(screen.queryByRole('button', { name: /^not an issue$/i })).toBeNull()
    expect(screen.queryByRole('button', { name: /restore/i })).toBeNull()
  })

  it('takes a mark back with Restore', () => {
    const onRestore = vi.fn()
    renderReview(state({ findings: [marked] }), {
      marks: { viewerId: 'u-1', pending: null, onRestore },
    })

    fireEvent.click(screen.getByRole('button', { name: /restore/i }))

    expect(onRestore).toHaveBeenCalledWith('m'.repeat(64))
  })

  it('keeps a button busy while its mark is in flight, so a second click cannot race it', () => {
    renderReview(state({ findings: [open] }), {
      marks: { viewerId: 'u-1', pending: 'o'.repeat(64), onMark: vi.fn() },
    })

    expect(screen.getByRole('button', { name: /marking/i })).toBeDisabled()
  })

  it('names a mark the review no longer raises, and lets it go', () => {
    const onRestore = vi.fn()
    const gone: FindingDismissal = {
      ...MARK, fingerprint: 'g'.repeat(64), title: 'Module placed at the repository root',
      file_path: 'export_report.py', line: 3,
    }
    renderReview(state({ findings: [open], unmatched_dismissals: [gone] }), {
      marks: { viewerId: 'u-1', pending: null, onRestore },
    })

    const notice = screen.getByRole('region', { name: 'Earlier marks' })
    expect(within(notice).getByText('Module placed at the repository root')).toBeInTheDocument()
    expect(notice.textContent).toContain('export_report.py:3')
    expect(notice.textContent).toMatch(/raised it again in other words/i)
    fireEvent.click(within(notice).getByRole('button', { name: /forget/i }))
    expect(onRestore).toHaveBeenCalledWith('g'.repeat(64))
  })
})

describe('a finding that breaks a project rule', () => {
  // Defect b23c7fb8 (keycloak, 2026-11-03): the screen promised "checked against your project's
  // rules", and no finding could say which rule it broke — `rule` carried the reviewer's own
  // label. review-service now resolves the name the reviewer copied against the rules that call
  // was given (`violates_name`), and only then is a rule named here.
  it('names the rule on the finding itself, not behind "Why this matters"', () => {
    renderReview(state({ findings: [finding({
      violates_fqn: 'p::convention/permission-check',
      violates_name: 'Every path that returns an object applies the same permission check',
    })] }))

    const named = screen.getByTestId('finding-rule')
    expect(named.textContent).toMatch(
      /Breaks the project rule.*Every path that returns an object applies the same permission check/,
    )
  })

  it('names no rule when the reviewer named none the call was given', () => {
    // The control, and the old defect's shape: `rule` (the finding's kind) is never shown as a rule.
    renderReview(state({ findings: [finding({ rule: 'missing-permission-check', category: 'security',
      reasoning: 'every other endpoint checks' })] }))

    expect(screen.queryByTestId('finding-rule')).not.toBeInTheDocument()
    expect(screen.queryByText(/Rule: missing-permission-check/)).not.toBeInTheDocument()
  })
})
