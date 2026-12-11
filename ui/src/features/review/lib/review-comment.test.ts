import { describe, expect, it } from 'vitest'
import type { ReviewFinding } from '../api/use-review-state'
import { composeLineComment, composeReviewComment } from './review-comment'

/** Whoever the project chose — a fixture's input, not a default the page knows. */
const REVIEWER = 'claude-sonnet-5'

/**
 * The comment a review is published to a merge request as. People answer it for
 * months, so what it claims is pinned here word for word: the finding's name, the
 * code it points at, and which commit and model the review stands behind.
 */

function finding(overrides: Partial<ReviewFinding> = {}): ReviewFinding {
  return {
    rule: 'project-layout',
    judgement: 'The module sits at the repository root.',
    places: [{ file_path: 'export_report.py', line: 2 }],
    severity: 'critical',
    category: 'project-layout',
    suggestion: 'Move it under `src/`.',
    reasoning: 'Every other module lives in a package.',
    fingerprint: 'f'.repeat(64),
    second_pass: 'performed',
    title: 'Module sits at the repository root',
    excerpt: {
      start_line: 1,
      lines: [
        { text: '"""Export a report."""', added: true },
        { text: 'import os', added: true },
        { text: 'import sys', added: true },
      ],
      focus_first: 2,
      focus_last: 2,
      omitted: 0,
    },
    dismissal: null,
    not_on_a_line_because: '',
    ...overrides,
  }
}

const RECORDED = { reviewedSha: '675321f0c1d2e3f4', reviewerModel: REVIEWER }

describe('composeReviewComment', () => {
  it('heads each finding with its name, its grade and its topic', () => {
    const body = composeReviewComment({ branch: 'feat/x', findings: [finding()], provenance: RECORDED })

    expect(body).toContain('**1. Module sits at the repository root** · `critical` · `project-layout`')
  })

  it('names a finding stored before titles by its category, as the screen does', () => {
    const body = composeReviewComment({
      branch: 'feat/x', findings: [finding({ title: '' })], provenance: RECORDED,
    })

    expect(body).toContain('**1. Project layout** · `critical`')
  })

  it('quotes the code the finding points at — the quoted lines, in the file’s language', () => {
    const body = composeReviewComment({ branch: 'feat/x', findings: [finding()], provenance: RECORDED })

    expect(body).toContain('```python\nimport os\n```')
    // Context lines are the screen's; the comment carries what the finding is ABOUT.
    expect(body).not.toContain('import sys')
  })

  it('keeps its fence closed around code that holds backticks itself', () => {
    const body = composeReviewComment({
      branch: 'feat/x',
      findings: [
        finding({
          places: [{ file_path: 'docs/a.md', line: 1 }],
          excerpt: {
            start_line: 1, lines: [{ text: 'Use ```bash fences```', added: true }],
            focus_first: 1, focus_last: 1, omitted: 0,
          },
        }),
      ],
      provenance: RECORDED,
    })

    expect(body).toContain('````markdown\nUse ```bash fences```\n````')
  })

  it('says how many quoted lines it left out rather than cutting them in silence', () => {
    const body = composeReviewComment({
      branch: 'feat/x',
      findings: [finding({ excerpt: { ...finding().excerpt!, omitted: 3 } })],
      provenance: RECORDED,
    })

    expect(body).toContain('_… 3 more quoted lines._')
  })

  it('quotes no code for a finding stored without it', () => {
    const body = composeReviewComment({
      branch: 'feat/x', findings: [finding({ excerpt: null })], provenance: RECORDED,
    })

    expect(body).not.toContain('```')
  })

  it('names the commit and the model the review stands behind', () => {
    const body = composeReviewComment({ branch: 'feat/x', findings: [finding()], provenance: RECORDED })

    expect(body).toContain(`_Reviewed at \`675321f0\` by ${REVIEWER}._`)
    expect(body).not.toContain('not recorded')
  })

  it('says what it cannot name, rather than naming the default model', () => {
    const body = composeReviewComment({
      branch: 'feat/x', findings: [finding()], provenance: { reviewedSha: '', reviewerModel: '' },
    })

    expect(body).toContain('_Which commit and which model reviewed this was not recorded._')
    expect(body).not.toContain(REVIEWER)
  })

  it('names the half it has when only one was recorded', () => {
    const body = composeReviewComment({
      branch: 'feat/x',
      findings: [finding()],
      provenance: { reviewedSha: '', reviewerModel: REVIEWER },
    })

    expect(body).toContain(`_Reviewed by ${REVIEWER}; the commit was not recorded._`)
  })

  describe('says why each finding in the note is not on its line (ADR-162)', () => {
    // Until ADR-162 the note stood in for every line comment and could only count
    // the findings that "would have been" inline. Now the findings that can go on
    // their lines do, and each one left in the note says why it is there.
    it('gives every finding in the note its own reason, under its place', () => {
      const body = composeReviewComment({
        branch: 'feat/x',
        findings: [finding()],
        provenance: RECORDED,
        notOnLine: new Map([['f'.repeat(64), 'it is on a line this change did not add']]),
      })

      const lines = body.split('\n')
      const place = lines.indexOf('_export_report.py:2_')
      expect(lines[place + 1]).toBe('')
      expect(lines[place + 2]).toBe('_Not on its line: it is on a line this change did not add._')
    })

    it('says how many more went on their lines, when some did', () => {
      const body = composeReviewComment({
        branch: 'feat/x', findings: [finding()], provenance: RECORDED, onLines: 2,
      })

      expect(body.split('\n')[0]).toBe(
        '**AI Council review** — 1 finding on `feat/x`; 2 more are comments on their lines',
      )
    })

    it('carries no footer about lines any more', () => {
      const body = composeReviewComment({ branch: 'feat/x', findings: [finding()], provenance: RECORDED })

      expect(body).not.toMatch(/Posted as one note/)
    })
  })

  it('is empty when there is nothing to publish', () => {
    expect(composeReviewComment({ branch: 'feat/x', findings: [], provenance: RECORDED })).toBe('')
  })
})

describe('composeLineComment — one finding, on its own line (ADR-162)', () => {
  it('heads with the name, the grade and the topic, then says what, how and why', () => {
    const body = composeLineComment({ branch: 'feat/x', finding: finding(), provenance: RECORDED })

    expect(body.split('\n')).toEqual([
      '**Module sits at the repository root** · `critical` · `project-layout`',
      '',
      'The module sits at the repository root.',
      '',
      '**Suggestion.** Move it under `src/`.',
      '',
      '**Why.** Every other module lives in a package.',
      '',
      `_AI Council review of \`feat/x\` — reviewed at \`675321f0\` by ${REVIEWER}._`,
    ])
  })

  it('names no place and quotes no code: it sits on the line it is about', () => {
    const body = composeLineComment({ branch: 'feat/x', finding: finding(), provenance: RECORDED })

    expect(body).not.toContain('export_report.py')
    expect(body).not.toContain('```')
  })

  it('names the lines when the finding spans more than the one it hangs on', () => {
    const spanning = finding({
      excerpt: { ...finding().excerpt!, focus_first: 2, focus_last: 3 },
    })

    const body = composeLineComment({ branch: 'feat/x', finding: spanning, provenance: RECORDED })

    expect(body.split('\n').slice(1, 4)).toEqual(['', '_Lines 2–3._', ''])
  })

  it('counts the quoted lines that were not kept into the range', () => {
    const long = finding({
      excerpt: { ...finding().excerpt!, focus_first: 2, focus_last: 3, omitted: 5 },
    })

    const body = composeLineComment({ branch: 'feat/x', finding: long, provenance: RECORDED })

    expect(body).toContain('_Lines 2–8._')
  })

  it('names what of the provenance was not recorded, in the same words as the note', () => {
    const body = composeLineComment({
      branch: 'feat/x', finding: finding(), provenance: { reviewedSha: '', reviewerModel: '' },
    })

    expect(body.split('\n').at(-1)).toBe(
      '_AI Council review of `feat/x` — which commit and which model reviewed this was not recorded._',
    )
    expect(body).not.toContain(REVIEWER)
  })

  it('says ungraded rather than a grade nobody gave', () => {
    const body = composeLineComment({
      branch: 'feat/x', finding: finding({ severity: '' }), provenance: RECORDED,
    })

    expect(body.split('\n')[0]).toContain('`ungraded`')
  })
})
