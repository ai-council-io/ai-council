/**
 * HK-D25 rule 8 on the screen: an entry whose writer's branch was not measured, and an entry held
 * because its branch is not established, say so where a person reads them — a badge in the listing and
 * a notice above the body. The fields are the ones graph-service puts beside the entry
 * (`claim_delivery.beside_entries` → `line_unmeasured`; `held_reason`, `held_lines` on the node).
 * A person is offered no action (HK-D25: knowledge is managed by the system and the agent).
 *
 * What turns these red: either badge or notice missing; the held state not winning over the mark;
 * the offered branches not named; a button in the notice; the notice below the body; a mark on an
 * entry that carries none; the "Filters" count not counting the filter.
 */
import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { TooltipProvider } from '@/components/ui/tooltip'
import type { KnowledgeDetail, KnowledgeItem } from '@/types/api'
import { lineBadge } from '../lib/line-marks'
import { narrowingCount, type KnowledgeFilters } from '../lib/use-knowledge-filters'
import { DetailPanel } from './DetailPanel'
import { KnowledgeCard } from './KnowledgeCard'

const UNMEASURED = 'the session declared no working tree'
const HELD = 'branch not established: the writing session read entries of two unrelated branches'

type Marks = Pick<KnowledgeItem, 'line_unmeasured' | 'held_reason' | 'held_at' | 'held_lines' | 'held_author_lines'>

function item(marks: Marks = {}): KnowledgeItem {
  return {
    fqn: 'knowledge/note/plan',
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

function detail(marks: Marks = {}): KnowledgeDetail {
  return {
    fqn: 'knowledge/note/plan',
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

function renderCard(entry: KnowledgeItem) {
  return render(
    <TooltipProvider>
      <KnowledgeCard entry={entry} onDelete={() => {}} onEdit={() => {}} />
    </TooltipProvider>,
  )
}

function renderPanel(d: KnowledgeDetail) {
  return render(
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
    </TooltipProvider>,
  )
}

describe('lineBadge — what the listing says beside an entry', () => {
  it('names a held entry before its unmeasured mark, as the agent listing does', () => {
    expect(lineBadge({ held_reason: HELD, line_unmeasured: UNMEASURED })?.label).toBe('held')
    expect(lineBadge({ line_unmeasured: UNMEASURED })?.label).toBe('branch not measured')
  })

  it('says nothing for an entry with neither, or with blank reasons', () => {
    expect(lineBadge({})).toBeNull()
    expect(lineBadge({ line_unmeasured: '  ', held_reason: '' })).toBeNull()
  })
})

describe('an entry with an unmeasured or held branch, in the listing', () => {
  it('carries a badge for an entry whose writer was not measured', () => {
    renderCard(item({ line_unmeasured: UNMEASURED }))
    expect(screen.getByText('branch not measured')).toBeTruthy()
  })

  it('carries a badge for a held entry', () => {
    renderCard(item({ held_reason: HELD, line_unmeasured: UNMEASURED }))
    expect(screen.getByText('held')).toBeTruthy()
    expect(screen.queryByText('branch not measured')).toBeNull()
  })

  it('carries neither for an ordinary entry', () => {
    renderCard(item())
    expect(screen.queryByText('branch not measured')).toBeNull()
    expect(screen.queryByText('held')).toBeNull()
  })
})

describe('an entry with an unmeasured or held branch, in the panel', () => {
  it('says the writer was not measured, why, and where Council put it — above the body', () => {
    renderPanel(detail({ line_unmeasured: UNMEASURED }))
    const notice = screen.getByTestId('line-marks-notice')
    expect(within(notice).getByText("Its writer's branch was not measured")).toBeTruthy()
    expect(notice.textContent).toContain(UNMEASURED)
    expect(notice.textContent).toContain('knowledge of the project')
    const body = screen.getByText('BODY of the note')
    expect(notice.compareDocumentPosition(body) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('says a held entry is not knowledge yet, why, and which branches its writer may choose', () => {
    renderPanel(detail({ held_reason: HELD, held_lines: ['feat/a', 'feat/b'], line_unmeasured: UNMEASURED }))
    const notice = screen.getByTestId('line-marks-notice')
    expect(within(notice).getByText('Held — not knowledge yet')).toBeTruthy()
    expect(notice.textContent).toContain(HELD)
    expect(within(notice).getByText('feat/a')).toBeTruthy()
    expect(within(notice).getByText('feat/b')).toBeTruthy()
    // HK-D25: the person is told, never asked to act.
    expect(within(notice).queryByRole('button')).toBeNull()
  })

  it('says a held entry with no offered branches waits for review, naming none', () => {
    renderPanel(detail({ held_reason: HELD }))
    const notice = screen.getByTestId('line-marks-notice')
    expect(notice.textContent).toContain(HELD)
    expect(notice.textContent).not.toContain('Offered branches')
    expect(notice.textContent).not.toContain('checkouts reported on')
  })

  it("names the branches its writer's checkouts reported on apart from the ones an agent may choose", () => {
    renderPanel(detail({ held_reason: HELD, held_author_lines: ['feat/x', 'feat/y'] }))
    const notice = screen.getByTestId('line-marks-notice')
    expect(notice.textContent).toContain("Branches its writer's checkouts reported on")
    // HK-D25: the review checks it on these after the default branch, and places it where it holds.
    expect(notice.textContent).toContain('the knowledge review checks it on these and places it on the one where it holds')
    expect(within(notice).getByText('feat/x')).toBeTruthy()
    expect(within(notice).getByText('feat/y')).toBeTruthy()
    // HK-D25: these are the review's to check, never the agent's options.
    expect(notice.textContent).not.toContain('Offered branches')
  })

  it('says nothing of the kind for an ordinary entry', () => {
    renderPanel(detail())
    expect(screen.queryByTestId('line-marks-notice')).toBeNull()
  })
})

describe('the "Filters" count', () => {
  const filters = (over: Partial<KnowledgeFilters>): KnowledgeFilters =>
    ({
      typeFilter: null, showDrafts: false, showMyDrafts: false, showDeleted: false, branch: '',
      showUnmeasured: false, ...over,
    }) as KnowledgeFilters

  it('counts the "Branch not measured" filter when it is on', () => {
    expect(narrowingCount(filters({}))).toBe(0)
    expect(narrowingCount(filters({ showUnmeasured: true }))).toBe(1)
  })
})
