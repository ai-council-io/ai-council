/**
 * What knowledge review marked on an entry, on the screen a person reads it (KR-41, KR-42): one block
 * above the body in the panel, badges in the listing — the same marks an agent is told, read-only. The
 * claims are what the producer hands the page (`../lib/__fixtures__/review-claims.json`: saved from the
 * stand's gateway, or made by graph-service's `claim_payload` for a kind the stand did not hold).
 *
 * What turns these red: a mark missing from the block or the listing; the block below the body or
 * drawn for an entry review marked nothing on; a warning drawn neutral; a supersession told as
 * "replaced" or "history"; no way to the other entry; anything in the block a person could press.
 */
import { render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { describe, expect, it } from 'vitest'

import { TooltipProvider } from '@/components/ui/tooltip'
import type { KnowledgeDetail, KnowledgeItem, ReviewClaim } from '@/types/api'
import fixtures from '../lib/__fixtures__/review-claims.json'
import { DetailPanel } from './DetailPanel'
import { KnowledgeCard } from './KnowledgeCard'

const F = fixtures as unknown as Record<string, { source: string; claim: ReviewClaim }>
const PID = '11111111-2222-3333-4444-555555555555'
const PART = 'KR-37 replaces the KR-14 detail on how checks_pending is computed. The rest of KR-14 stands'
const NEWER = {
  fqn: `${PID}::knowledge/decision/a4f0`, title: 'checks_pending is the last pass', type: 'decision',
  since_commit: '93df077ae604', wording: PART,
}
const OLDER = { ...NEWER, fqn: `${PID}::knowledge/decision/8796`, title: 'KR-14 completes pending checks' }

function detail(claim?: ReviewClaim): KnowledgeDetail {
  return {
    fqn: `${PID}::knowledge/decision/8796`, type: 'decision', title: 'KR-14 completes pending checks',
    content: 'BODY of the decision', format: 'markdown', tags: [], affected_patterns: [],
    created_at: null, updated_at: null, claim,
  }
}

function item(claim?: ReviewClaim): KnowledgeItem {
  return {
    fqn: `${PID}::knowledge/decision/8796`, type: 'decision', title: 'KR-14 completes pending checks',
    format: 'markdown', tags: [], linked_count: 0, created_at: null, updated_at: null, deleted_at: null, claim,
  }
}

function superseded(over: Partial<ReviewClaim> = {}): ReviewClaim {
  return { ...F.outdated.claim, kind: 'decision', standing: 'superseded', label: { ...F.superseded.claim.label! }, ...over }
}

function renderPanel(d: KnowledgeDetail) {
  return render(
    <MemoryRouter>
      <TooltipProvider>
        <DetailPanel
          detail={d}
          isLoading={false}
          isDeleted={false}
          editing={false}
          isSaving={false}
          onClose={() => {}}
          onStartEdit={() => {}}
          onCancelEdit={() => {}}
          onSave={() => {}}
          onDelete={() => {}}
          onRestore={() => {}}
        />
      </TooltipProvider>
    </MemoryRouter>,
  )
}

function renderCard(claim?: ReviewClaim) {
  return render(
    <TooltipProvider>
      <KnowledgeCard entry={item(claim)} onDelete={() => {}} onEdit={() => {}} />
    </TooltipProvider>,
  )
}

describe('an entry review found superseded, in the panel (KR-41)', () => {
  it('says what superseded it in the reviewer\'s words, above the body', () => {
    renderPanel(detail(superseded({ replaced_by: [NEWER] })))

    const notice = screen.getByTestId('review-marks')
    expect(within(notice).getByText(/Superseded by/)).toBeTruthy()
    expect(within(notice).getByText(PART)).toBeTruthy()
    const link = within(notice).getByRole('link', { name: NEWER.title })
    expect(link.getAttribute('href')).toBe(`/projects/${PID}/knowledge/decision/a4f0`)
    const body = screen.getByText('BODY of the decision')
    expect(notice.compareDocumentPosition(body) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(notice.textContent).not.toMatch(/replaced|history/i)
  })

  it('without words, says to read the other entry before relying on this one', () => {
    renderPanel(detail(superseded({ replaced_by: [{ ...NEWER, wording: '' }] })))

    const notice = screen.getByTestId('review-marks')
    expect(within(notice).getByText('Read that one before relying on this.')).toBeTruthy()
  })

  it('on the superseding entry, says what it supersedes in the same words', () => {
    renderPanel(detail(superseded({ standing: 'current', replaces: [OLDER] })))

    const notice = screen.getByTestId('review-marks')
    expect(within(notice).getByText(/Supersedes/)).toBeTruthy()
    expect(within(notice).getByRole('link', { name: OLDER.title })).toBeTruthy()
    expect(within(notice).getByText(PART)).toBeTruthy()
    expect(within(notice).getByText(/since 93df077a/)).toBeTruthy()
  })
})

describe('every other mark review set, in the panel (KR-42)', () => {
  it.each([
    ['outdated', /^Outdated at /],
    ['diverges_decision', /^The code diverges from this decision at /],
    ['other_code_decision', /^A decision; the code under it has moved since it was checked/],
    ['other_code_description', /^Held on other code/],
    ['pending_three', /^Held at c0ffee12; not fully compared with this branch yet$/],
    ['measured', /^Measured \d{4}-\d{2}-\d{2}$/],
  ])('draws the %s mark above the body', (name, head) => {
    renderPanel(detail(F[name].claim))

    const notice = screen.getByTestId('review-marks')
    const row = within(notice).getByText(head).closest('[data-mark]') as HTMLElement
    expect(row).toBeTruthy()
    const body = screen.getByText('BODY of the decision')
    expect(notice.compareDocumentPosition(body) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(within(notice).getByText('Found by knowledge review.')).toBeTruthy()
  })

  it('prints what the code does now under an outdated mark', () => {
    const c = F.outdated.claim
    renderPanel(detail(c))
    expect(screen.getByText(`The code now: ${c.label!.divergence.trim()}`)).toBeTruthy()
  })

  it('draws warnings in the warning tone and the rest neutral', () => {
    renderPanel(detail(F.diverges_on_other_code.claim))
    renderPanel(detail(F.pending_one.claim))
    const tones = screen.getAllByTestId('review-marks').flatMap((n) =>
      [...n.querySelectorAll('[data-mark]')].map((r) => r.getAttribute('data-tone')),
    )
    expect(tones).toEqual(['warning', 'neutral'])
  })

  it('names the disputing entry as a link to it, with the reviewer\'s words', () => {
    const c = F.disputed.claim
    renderPanel(detail(c))

    const notice = screen.getByTestId('review-marks')
    const other = c.disputes![0]
    const link = within(notice).getByRole('link', { name: other.title })
    const [type, id] = other.fqn.split('::knowledge/')[1].split('/')
    expect(link.getAttribute('href')).toBe(`/projects/${other.fqn.split('::')[0]}/knowledge/${type}/${id}`)
    expect(within(notice).getByText(other.wording.trim())).toBeTruthy()
  })

  it('keeps the agent\'s order, and closes with the earlier-text caveat once', () => {
    const c = F.diverges_on_other_code.claim
    const all: ReviewClaim = { ...c, replaced_by: [NEWER], disputes: F.disputed.claim.disputes, replaces: [OLDER] }
    renderPanel(detail(all))

    const notice = screen.getByTestId('review-marks')
    const rows = [...notice.querySelectorAll('[data-mark]')].map((r) => r.getAttribute('data-mark'))
    expect(rows).toEqual(['label', 'superseded_by', 'disputed_by', 'supersedes'])
    const caveat = within(notice).getByText('Review read an earlier version of this entry; it was edited since.')
    const last = [...notice.querySelectorAll('[data-mark]')].at(-1)!
    expect(last.compareDocumentPosition(caveat) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(within(notice).getAllByText('Found by knowledge review.')).toHaveLength(1)
  })

  it('gives a person nothing to press: the only way out is a link to another entry', () => {
    const c = F.diverges_on_other_code.claim
    renderPanel(detail({ ...c, replaced_by: [NEWER], disputes: F.disputed.claim.disputes }))

    const notice = screen.getByTestId('review-marks')
    expect(within(notice).queryAllByRole('button')).toEqual([])
    expect(notice.querySelectorAll('input, select, textarea, [role="checkbox"]')).toHaveLength(0)
  })

  it('draws nothing for an entry review found to hold, never checked, or with no claim', () => {
    renderPanel(detail(F.verified_earlier_text.claim))
    renderPanel(detail(F.not_checked_on_code.claim))
    renderPanel(detail())
    expect(screen.queryByTestId('review-marks')).toBeNull()
  })
})

describe('what review marked, in the listing', () => {
  it('carries the badge mcp-server prints for a supersession, in the words review established', () => {
    renderCard(superseded({ replaced_by: [NEWER] }))
    const badge = screen.getByText('superseded, whole or part')
    expect(badge.closest('[title]')?.getAttribute('title')).toBe(`Superseded by ${NEWER.title}: ${PART}`)
  })

  it.each([
    ['outdated', 'outdated'],
    ['diverges_decision', 'code diverges'],
    ['other_code_description', 'checked on other code'],
    ['pending_one', 'not compared yet'],
    ['disputed', 'disputed'],
  ])('carries the %s badge, titled with the mark it stands for', (name, text) => {
    renderCard(F[name].claim)
    const badge = screen.getByText(text)
    expect(badge.closest('[title]')?.getAttribute('title')).toBeTruthy()
  })

  it('carries no review badge for the superseding entry, a measurement, a hold, or no claim', () => {
    renderCard(superseded({ standing: 'current', replaces: [OLDER] }))
    renderCard(F.measured.claim)
    renderCard(F.verified_earlier_text.claim)
    renderCard()
    for (const text of [
      'superseded, whole or part', 'outdated', 'code diverges', 'checked on other code', 'not compared yet', 'disputed',
    ]) {
      expect(screen.queryByText(text)).toBeNull()
    }
  })
})
