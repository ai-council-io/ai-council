import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'

import type {
  CollectionGeneration,
  VectorCollectionTally,
  VectorIndexReport,
  VectorReconcilePass,
} from '../api/use-vector-index'

let report: { data?: VectorIndexReport; isLoading: boolean; isError: boolean }

vi.mock('../api/use-vector-index', () => ({
  useVectorIndex: () => report,
}))

import { VectorIndexSection } from './VectorIndexSection'

const HOUR = 3_600_000

function tally(over: Partial<VectorCollectionTally> = {}): VectorCollectionTally {
  return {
    name: 'code_elements',
    scanned: 341_085,
    removed_absent: 0,
    removed_retired: 0,
    kept: 341_085,
    without_fqn: 0,
    unreadable_pages: 0,
    not_removed: 0,
    removed_examples: [],
    ...over,
  }
}

function pass(over: Partial<VectorReconcilePass> = {}, startedHoursAgo = 0.2): VectorReconcilePass {
  const started = Date.now() - startedHoursAgo * HOUR
  return {
    started_at: new Date(started).toISOString(),
    finished_at: new Date(started + 41_000).toISOString(),
    interval_seconds: 3_600,
    failure: null,
    collections: [
      tally(),
      tally({ name: 'architecture', scanned: 39_738, kept: 39_738 }),
      tally({ name: 'architecture_insights', scanned: 2_707, kept: 2_707 }),
    ],
    ...over,
  }
}

function reconciled(latest: VectorReconcilePass, lastRemoval: VectorReconcilePass | null = null) {
  report = {
    data: { reconciled: true, latest, last_removal: lastRemoval, generations: [], generations_error: null },
    isLoading: false,
    isError: false,
  }
}

beforeEach(() => {
  reconciled(pass())
})

describe('VectorIndexSection (ADR-191)', () => {
  it('says it could not read the report, not that the index is clean', () => {
    report = { data: undefined, isLoading: false, isError: true }
    render(<VectorIndexSection />)
    expect(screen.getByText(/could not be read/i)).toBeInTheDocument()
    expect(screen.queryByText('The index matches the graph')).toBeNull()
  })

  it('tells "no pass has run" apart from "a pass removed nothing"', () => {
    report = {
      data: { reconciled: false, latest: null, last_removal: null, generations: [], generations_error: null },
      isLoading: false,
      isError: false,
    }
    render(<VectorIndexSection />)
    expect(screen.getByText(/no pass has run yet/i)).toBeInTheDocument()
    expect(screen.queryByText('The index matches the graph')).toBeNull()
  })

  it('says a pass that checked everything and removed nothing found the index matching', () => {
    render(<VectorIndexSection />)
    expect(screen.getByText('The index matches the graph')).toBeInTheDocument()
    const ledger = screen.getByTestId('vector-index-ledger')
    expect(ledger).toHaveTextContent('383,530')
    expect(ledger).toHaveTextContent(/took 41 s/i)
    expect(ledger).toHaveTextContent(/every 1 h/i)
  })

  it('labels each figure inside its own row, so a narrow screen can stack the row', () => {
    // At 390 px the four-column table left a collection name ~90 px: names broke mid-word and
    // the "collection" and "looked at" headers ran together. A phone shows each row as the name
    // over three labelled figures, so the labels must travel with the row, not only the header.
    render(<VectorIndexSection />)
    const row = screen.getByTestId('vector-collection-architecture_insights')
    expect(within(row).getByText('looked at')).toBeInTheDocument()
    expect(within(row).getByText('removed')).toBeInTheDocument()
    expect(within(row).getByText('left')).toBeInTheDocument()
  })

  it('does not claim a match for points it left unchecked, and says why they were left', () => {
    reconciled(pass({
      collections: [tally({ scanned: 341_085, kept: 341_080, without_fqn: 5 })],
    }))
    render(<VectorIndexSection />)
    expect(screen.queryByText('The index matches the graph')).toBeNull()
    expect(screen.getByText(/nothing to remove among the points checked/i)).toBeInTheDocument()
    const row = screen.getByTestId('vector-collection-code_elements')
    expect(row).toHaveTextContent(/5 without an FQN/i)
  })

  it('names what the latest pass removed, per collection, down to the FQNs', () => {
    reconciled(pass({
      collections: [
        tally({ scanned: 341_088, removed_absent: 3, removed_examples: ['p::module/a', 'p::module/b', 'p::package/c'] }),
        tally({ name: 'architecture_insights', scanned: 2_734, kept: 2_707, removed_absent: 19, removed_retired: 8,
                removed_examples: ['p::knowledge/note/gone'] }),
      ],
    }))
    render(<VectorIndexSection />)
    expect(screen.getByText(/removed 30 points whose source is gone/i)).toBeInTheDocument()
    const insights = screen.getByTestId('vector-collection-architecture_insights')
    expect(insights).toHaveTextContent(/19 no source/i)
    expect(insights).toHaveTextContent(/8 deleted knowledge/i)

    fireEvent.click(screen.getByText(/show the fqns it named/i))
    expect(screen.getByText('p::knowledge/note/gone')).toBeVisible()
    // 27 removed, one named: the list says it is a sample, not everything.
    expect(screen.getByTestId('vector-removed-architecture_insights')).toHaveTextContent(/1 of 27/)
  })

  it('keeps the last removal beside a quiet latest pass', () => {
    const cleaned = pass({
      collections: [tally({ name: 'architecture', scanned: 39_746, kept: 39_738, removed_absent: 8,
                            removed_examples: ['p::endpoint/GET /gone'] })],
    }, 3)
    reconciled(pass(), cleaned)
    render(<VectorIndexSection />)
    expect(screen.getByText('The index matches the graph')).toBeInTheDocument()
    const removal = screen.getByTestId('vector-last-removal')
    expect(removal).toHaveTextContent(/last removal/i)
    expect(removal).toHaveTextContent(/8 points/)
    fireEvent.click(within(removal).getByText(/show the fqns it named/i))
    expect(within(removal).getByText('p::endpoint/GET /gone')).toBeVisible()
  })

  it('does not repeat the removal when the latest pass is the one that removed', () => {
    const latest = pass({ collections: [tally({ scanned: 341_088, removed_absent: 3 })] })
    reconciled(latest, latest)
    render(<VectorIndexSection />)
    expect(screen.queryByTestId('vector-last-removal')).toBeNull()
  })

  it('says a pass that stopped early did not look at everything, and why', () => {
    reconciled(pass({
      failure: 'code_elements: a page could not be read after 120000 points, so the rest of the '
        + 'collection was not looked at (qdrant went away)',
      collections: [tally({ scanned: 120_000, kept: 120_000, unreadable_pages: 1 })],
    }))
    render(<VectorIndexSection />)
    expect(screen.getByText(/did not look at everything/i)).toBeInTheDocument()
    expect(screen.getByText(/qdrant went away/)).toBeInTheDocument()
    expect(screen.queryByText('The index matches the graph')).toBeNull()
    expect(screen.getByTestId('vector-collection-code_elements')).toHaveTextContent(/1 page not read/i)
  })

  it('says the report is old when no pass ran for two intervals', () => {
    reconciled(pass({}, 5))
    render(<VectorIndexSection />)
    expect(screen.getByTestId('vector-index-stale')).toHaveTextContent(/may have stopped/i)
  })

  it('reads ten times the largest collection in whole figures', () => {
    reconciled(pass({ collections: [tally({ scanned: 3_410_850, kept: 3_410_850 })] }))
    render(<VectorIndexSection />)
    expect(screen.getByTestId('vector-collection-code_elements')).toHaveTextContent('3,410,850')
  })

  it('names what it does not check, where it is read', () => {
    render(<VectorIndexSection />)
    const blindSpot = screen.getByTestId('vector-index-blind-spot')
    expect(blindSpot).toHaveTextContent(/up to date/i)
    // Points of a project being analysed are judged like any other since 2026-09-30 (ADR-191).
    expect(blindSpot).not.toHaveTextContent(/being analysed/i)
  })
})


function generation(over: Partial<CollectionGeneration> = {}): CollectionGeneration {
  return {
    collection: 'code_elements',
    physical: 'code_elements',
    model: 'BAAI/bge-small-en-v1.5',
    registered_model: 'BAAI/bge-small-en-v1.5',
    points: 475_567,
    previous_physical: null,
    previous_model: null,
    building: null,
    ...over,
  }
}

function withGenerations(generations: CollectionGeneration[] | null, error: string | null = null) {
  report = {
    data: { reconciled: true, latest: pass(), last_removal: null, generations, generations_error: error },
    isLoading: false,
    isError: false,
  }
}

describe('VectorIndexSection — which model serves each collection (ADR-199)', () => {
  it('names the model of every collection and its rollback point', () => {
    withGenerations([
      generation(),
      generation({
        collection: 'architecture_insights', physical: 'architecture_insights__intfloat-multilingual-e5-large',
        model: 'intfloat/multilingual-e5-large', registered_model: 'intfloat/multilingual-e5-large', points: 6_893,
        previous_physical: 'architecture_insights', previous_model: 'BAAI/bge-small-en-v1.5',
      }),
    ])
    render(<VectorIndexSection />)
    const code = screen.getByTestId('vector-generation-code_elements')
    expect(within(code).getByText('BAAI/bge-small-en-v1.5')).toBeInTheDocument()
    expect(within(code).getByText('475,567 points now')).toBeInTheDocument()
    const knowledge = screen.getByTestId('vector-generation-architecture_insights')
    expect(within(knowledge).getByText(/Rollback point/)).toHaveTextContent('architecture_insights (BAAI/bge-small-en-v1.5)')
  })

  it('shows a move in progress: its stage, how far it got, and who answers meanwhile', () => {
    withGenerations([
      generation({
        collection: 'architecture_insights', registered_model: 'intfloat/multilingual-e5-large', points: 6_893,
        building: {
          physical: 'architecture_insights__intfloat-multilingual-e5-large', model: 'intfloat/multilingual-e5-large',
          stage: 'copying', copied: 3_200, failed: 0, failures: [], last_error: null,
          started_at: null, updated_at: null,
        },
      }),
    ])
    render(<VectorIndexSection />)
    const move = screen.getByTestId('vector-move-architecture_insights')
    expect(move).toHaveTextContent('is moving to intfloat/multilingual-e5-large')
    expect(move).toHaveTextContent('Stage: copying the points. 3,200 of 6,893 points carried.')
    expect(move).toHaveTextContent('Searches are answered by BAAI/bge-small-en-v1.5 until the switch.')
    expect(move.className).toContain('border-foreground/40')
  })

  it('says a blocked move is blocked, how many points, and which', () => {
    withGenerations([
      generation({
        collection: 'architecture_insights', registered_model: 'intfloat/multilingual-e5-large',
        building: {
          physical: 'x', model: 'intfloat/multilingual-e5-large', stage: 'blocked', copied: 6_890, failed: 3,
          failures: [{ point_id: 'p-1', reason: 'the point carries no text to embed' }],
          last_error: null, started_at: null, updated_at: null,
        },
      }),
    ])
    render(<VectorIndexSection />)
    const move = screen.getByTestId('vector-move-architecture_insights')
    expect(move).toHaveTextContent('cannot move to intfloat/multilingual-e5-large')
    expect(move).toHaveTextContent('3 points could not be carried')
    expect(move.className).toContain('border-amber-500/70')
    fireEvent.click(within(move).getByText(/Show the points it could not carry/))
    expect(within(move).getByText(/the point carries no text to embed/)).toBeInTheDocument()
    expect(within(move).getByText(/first 1 of 3/)).toBeInTheDocument()
  })

  it('says it could not read the models rather than showing none', () => {
    withGenerations(null, 'vector-service could not be asked: restarting')
    render(<VectorIndexSection />)
    expect(screen.getByTestId('vector-generations-error')).toHaveTextContent('vector-service could not be asked: restarting')
    expect(screen.queryByTestId('vector-generations')).toBeNull()
  })
})
