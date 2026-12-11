/**
 * R-KR-55 on the screen: an entry written over work its writer had not committed says so — the commit
 * the writer stood on and the files not on the line yet — as a badge in the listing and a notice above
 * the body; seven days on the notice says review was asked; an unread tree is said in the panel only.
 * The mark is the shape graph-service attaches (`claim_delivery.uncommitted_payload`).
 *
 * What turns these red: the badge or the notice missing on a waiting entry; either shown on an entry
 * with nothing waiting; the notice below the body; an unread tree badged in the listing.
 */
import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { TooltipProvider } from '@/components/ui/tooltip'
import type { KnowledgeDetail, KnowledgeItem, UncommittedWork } from '@/types/api'
import { DetailPanel } from './DetailPanel'
import { KnowledgeCard } from './KnowledgeCard'

const WAITING: UncommittedWork = {
  state: 'waiting',
  over: '0123456789abcdef0123',
  files: ['ai-council/scripts/install.sh'],
  written_at: '2026-10-08',
}
const OVERDUE: UncommittedWork = { ...WAITING, state: 'overdue' }
const UNREAD: UncommittedWork = { state: 'unknown', written_at: '2026-10-08' }

function item(uncommitted?: UncommittedWork): KnowledgeItem {
  return {
    fqn: 'knowledge/note/install',
    type: 'note',
    title: 'The install script syncs every member',
    format: 'markdown',
    tags: [],
    linked_count: 0,
    created_at: null,
    updated_at: null,
    deleted_at: null,
    uncommitted,
  }
}

function detail(uncommitted?: UncommittedWork): KnowledgeDetail {
  return {
    fqn: 'knowledge/note/install',
    type: 'note',
    title: 'The install script syncs every member',
    content: 'BODY of the note',
    format: 'markdown',
    tags: [],
    affected_patterns: [],
    created_at: null,
    updated_at: null,
    uncommitted,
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

describe('an entry written over uncommitted work, in the listing', () => {
  it('carries a badge while its work is not on the line', () => {
    renderCard(item(WAITING))
    expect(screen.getByText('work not on line yet')).toBeTruthy()
  })

  it('says seven days once review was asked', () => {
    renderCard(item(OVERDUE))
    expect(screen.getByText('work not on line, 7 days')).toBeTruthy()
  })

  it('carries nothing for an unread tree or an entry with nothing waiting', () => {
    renderCard(item(UNREAD))
    renderCard(item())
    expect(screen.queryByText(/work not on line/)).toBeNull()
  })
})

describe('an entry written over uncommitted work, in the panel', () => {
  it('names the commit and the files above the body', () => {
    renderPanel(detail(WAITING))

    const notice = screen.getByText('Describes work not on this line yet')
    expect(screen.getByText('0123456789ab')).toBeTruthy()
    expect(screen.getByText('ai-council/scripts/install.sh')).toBeTruthy()
    const body = screen.getByText('BODY of the note')
    expect(notice.compareDocumentPosition(body) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('says review was asked once seven days passed', () => {
    renderPanel(detail(OVERDUE))
    expect(screen.getByText('The work it describes is still not on this line')).toBeTruthy()
    expect(screen.getByText(/review was asked/)).toBeTruthy()
  })

  it('says an unread tree is unknown', () => {
    renderPanel(detail(UNREAD))
    expect(screen.getByText('Whether this describes uncommitted work is unknown')).toBeTruthy()
  })

  it('says nothing of the kind for an entry with nothing waiting', () => {
    renderPanel(detail())
    expect(screen.queryByText(/not on this line|uncommitted work/)).toBeNull()
  })
})
