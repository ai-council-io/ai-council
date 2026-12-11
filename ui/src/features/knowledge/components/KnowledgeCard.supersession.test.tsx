/**
 * Both ends of a declared supersession carry the same edge, and they must not read alike.
 *
 * Every row that reaches the card is a declared supersession (KC-2.21 removed the judge that
 * wrote undirected pairs), so the row on the REPLACEMENT says `sibling_is_stale`. The card used
 * to paint every row that was not `this_is_stale` as a red "contradicted" badge — a branch for
 * the judge's open pairs — which, with the judge gone, marked exactly one entry as disputed:
 * the one the author chose over the old one.
 */
import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { TooltipProvider } from '@/components/ui/tooltip'
import type { ContradictionItem, KnowledgeItem } from '@/types/api'
import { KnowledgeCard } from './KnowledgeCard'

function row(direction: ContradictionItem['direction']): ContradictionItem {
  return {
    fqn: 'knowledge/decision/other',
    title: 'The other entry',
    reason: 'the TTL moved to a day',
    source: 'declared',
    since: '2026-10-01T00:00:00Z',
    direction,
    stale_reason: '',
  }
}

function entry(contradictions: ContradictionItem[]): KnowledgeItem {
  return {
    fqn: 'knowledge/decision/this',
    type: 'decision',
    title: 'This entry',
    format: 'markdown',
    tags: [],
    linked_count: 1,
    created_at: null,
    updated_at: null,
    deleted_at: null,
    contradictions,
  }
}

function renderCard(item: KnowledgeItem) {
  return render(
    <TooltipProvider>
      <KnowledgeCard entry={item} onDelete={() => {}} onEdit={() => {}} />
    </TooltipProvider>,
  )
}

describe('KnowledgeCard supersession badge', () => {
  it('names the retired side as superseded', () => {
    renderCard(entry([row('this_is_stale')]))
    expect(screen.getByText('superseded on a point')).toBeTruthy()
  })

  it('names the replacement as the one that supersedes, never as contradicted', () => {
    renderCard(entry([row('sibling_is_stale')]))
    expect(screen.getByText('supersedes another')).toBeTruthy()
    expect(screen.queryByText(/contradicted/)).toBeNull()
    expect(screen.queryByText('superseded on a point')).toBeNull()
  })

  it('shows no badge on an entry no declaration names', () => {
    renderCard(entry([]))
    expect(screen.queryByText(/supersede/)).toBeNull()
  })
})
