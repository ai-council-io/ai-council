/**
 * ADR-233 on the screen (BR-4.7): which text of an entry a person reads among its revisions, said where they
 * read it — the same keys the agent is told from (`revision`, `revision_conflict`, `revision_conflict_review`;
 * mcp-server `tools/revision_marks.py`).
 *
 * What turns these red: the conflict not said, said below the body, or without a way to the other text; review's
 * verdict not said; the other text's link not its own path (`…/<id>@<n>`); a text opened by its own address offered
 * Edit or Delete, or not said for what it is; a branch's revision not named in the header; a listing badge missing
 * or drawn on an entry with no conflict.
 */
import { render, screen, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router'
import { describe, expect, it } from 'vitest'

import { TooltipProvider } from '@/components/ui/tooltip'
import type { KnowledgeDetail, KnowledgeItem } from '@/types/api'
import { entryHref } from '../lib/entry-link'
import { conflictBadge, conflictReviewSaid, shownText, textLabel } from '../lib/revision-marks'
import { DetailPanel } from './DetailPanel'
import { KnowledgeCard } from './KnowledgeCard'

const P = 'p1'
const ENTRY = `${P}::knowledge/note/plan`

type Revised = Pick<KnowledgeDetail, 'revision' | 'revision_conflict' | 'revision_conflict_review'>

function detail(marks: Revised = {}): KnowledgeDetail {
  return {
    fqn: ENTRY,
    type: 'note',
    title: 'The plan for the developers',
    content: 'BODY of the note',
    format: 'markdown',
    tags: [],
    affected_patterns: [],
    created_at: null,
    updated_at: null,
    ...marks,
  }
}

function renderPanel(d: KnowledgeDetail, address: string = ENTRY) {
  return render(
    <MemoryRouter initialEntries={[`/projects/${P}/knowledge/note/plan?q=x`]}>
      <TooltipProvider>
        <Routes>
          <Route
            path="/projects/:id/knowledge/:entryType?/:entryId?"
            element={
              <DetailPanel
                detail={d}
                isLoading={false}
                isDeleted={false}
                editing={false}
                isSaving={false}
                address={address}
                onClose={() => {}}
                onStartEdit={() => {}}
                onCancelEdit={() => {}}
                onSave={() => {}}
                onDelete={() => {}}
                onRestore={() => {}}
              />
            }
          />
        </Routes>
      </TooltipProvider>
    </MemoryRouter>,
  )
}

describe('which text the panel shows', () => {
  it('is the entry when the line reads its own text', () => {
    expect(shownText({ revision: '' }, ENTRY)).toEqual({ kind: 'entry' })
    expect(shownText({}, ENTRY)).toEqual({ kind: 'entry' })
  })

  it("is a branch's revision when the line chose one for the entry's address", () => {
    expect(shownText({ revision: `${ENTRY}@2` }, ENTRY)).toEqual({ kind: 'line-revision', address: `${ENTRY}@2` })
  })

  it('is a text read by its own address when that address was asked, with or without the project', () => {
    expect(shownText({ revision: `${ENTRY}@2` }, `${ENTRY}@2`)).toMatchObject({ kind: 'own-address', isHead: false })
    expect(shownText({ revision: `${ENTRY}@head` }, 'knowledge/note/plan@head')).toMatchObject({
      kind: 'own-address',
      isHead: true,
    })
  })

  it('names a text by what follows its entry', () => {
    expect(textLabel(`${ENTRY}@12`)).toBe('12')
    expect(textLabel(`${ENTRY}@head`)).toBe('head')
  })
})

describe("review's verdict on two texts", () => {
  it('says what review found, when, and in the reviewer words', () => {
    const said = conflictReviewSaid({
      relation: 'replaced_by',
      what: 'the other text names the new port',
      answered_at: '2026-12-09T10:00:00Z',
    })
    expect(said).toContain('(2026-12-09)')
    expect(said).toContain('the other text supersedes the one shown here')
    expect(said).toContain('the new port')
  })

  it('says nothing for no verdict or a relation it cannot name', () => {
    expect(conflictReviewSaid(null)).toBeNull()
    expect(conflictReviewSaid({ relation: 'something-new' })).toBeNull()
  })
})

describe('an entry whose text conflicts with another branch', () => {
  it('is said above the body, with a link to the other text by its own path', () => {
    renderPanel(detail({ revision: `${ENTRY}@3`, revision_conflict: `${ENTRY}@2` }))
    const notice = screen.getByTestId('revision-conflict-notice')
    expect(within(notice).getByText('Two branches edited this entry')).toBeTruthy()
    const link = within(notice).getByRole('link', { name: 'read the other text' })
    expect(link.getAttribute('href')).toBe(`/projects/${P}/knowledge/note/plan@2?q=x`)
    const body = screen.getByText('BODY of the note')
    expect(notice.compareDocumentPosition(body) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it("carries review's verdict when there is one", () => {
    renderPanel(
      detail({
        revision_conflict: `${ENTRY}@head`,
        revision_conflict_review: { relation: 'disputes', what: 'they disagree on the timeout' },
      }),
    )
    const notice = screen.getByTestId('revision-conflict-notice')
    expect(notice.textContent).toContain('contradict each other')
    expect(notice.textContent).toContain('they disagree on the timeout')
    expect(within(notice).getByRole('link').getAttribute('href')).toBe(`/projects/${P}/knowledge/note/plan@head?q=x`)
  })

  it('is not said for an entry without a conflict', () => {
    renderPanel(detail({ revision: `${ENTRY}@3` }))
    expect(screen.queryByTestId('revision-conflict-notice')).toBeNull()
  })
})

describe("a branch's revision as the text this branch reads", () => {
  it('is named in the header, and the entry stays editable', () => {
    renderPanel(detail({ revision: `${ENTRY}@3` }))
    expect(screen.getByText('revision 3')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Edit entry' })).toBeTruthy()
    expect(screen.queryByTestId('revision-text-notice')).toBeNull()
  })

  it('is not named for the entry own text', () => {
    renderPanel(detail())
    expect(screen.queryByText(/^revision /)).toBeNull()
  })
})

describe('a text opened by its own address', () => {
  it('says what it is, links to the entry, and offers no edit or delete', () => {
    renderPanel(detail({ revision: `${ENTRY}@2` }), `${ENTRY}@2`)
    const notice = screen.getByTestId('revision-text-notice')
    expect(within(notice).getByText("Revision 2 — one branch's text")).toBeTruthy()
    expect(within(notice).getByRole('link', { name: 'open the entry' }).getAttribute('href')).toBe(
      `/projects/${P}/knowledge/note/plan?q=x`,
    )
    expect(screen.queryByRole('button', { name: 'Edit entry' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Delete entry' })).toBeNull()
    expect(screen.queryByText('revision 2')).toBeNull()
  })

  it("names the entry's own text when the head was asked for", () => {
    renderPanel(detail({ revision: `${ENTRY}@head` }), `${ENTRY}@head`)
    expect(screen.getByText("The entry's own text")).toBeTruthy()
  })
})

describe('the listing', () => {
  function item(marks: Pick<KnowledgeItem, 'revision_conflict'> = {}): KnowledgeItem {
    return {
      fqn: ENTRY,
      type: 'note',
      title: 'The plan for the developers',
      format: 'markdown',
      tags: [],
      linked_count: 0,
      created_at: null,
      updated_at: null,
      deleted_at: null,
      ...marks,
    }
  }

  it('badges an entry whose text conflicts with another branch, and no other', () => {
    expect(conflictBadge({ revision_conflict: ' ' })).toBeNull()
    const { unmount } = render(
      <TooltipProvider>
        <KnowledgeCard entry={item({ revision_conflict: `${ENTRY}@2` })} onDelete={() => {}} onEdit={() => {}} />
      </TooltipProvider>,
    )
    expect(screen.getByText('revision conflict')).toBeTruthy()
    unmount()
    render(
      <TooltipProvider>
        <KnowledgeCard entry={item()} onDelete={() => {}} onEdit={() => {}} />
      </TooltipProvider>,
    )
    expect(screen.queryByText('revision conflict')).toBeNull()
  })
})

describe("a text's address", () => {
  it('keeps @ readable in the path', () => {
    expect(entryHref(P, `${ENTRY}@4`)).toBe(`/projects/${P}/knowledge/note/plan@4`)
  })
})
