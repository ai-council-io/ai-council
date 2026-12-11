/**
 * What a recorded branch pass repaired, said in one place for both screens (ADR-167, ADR-168).
 *
 * The rows these read come in three shapes, and each is asked for here: a pass that measured
 * and found something, a pass that measured and found nothing (0), and a pass that measured
 * nothing at all (null — every row before migration 067, and a pass that died first).
 */
import { describe, it, expect } from 'vitest'
import type { BranchSyncResult } from '../api/use-branches'
import { repairLines, repairsMeasured, summariseSync } from './sync-summary'

describe('repairLines', () => {
  it('says what the pass repaired and what it left, one line per fact', () => {
    const lines = repairLines({
      anchors_readmitted: 20, anchors_undecided: 1, deletions_deferred: 138,
      content_merges_unchecked: 4,
    })
    expect(lines.map((l) => l.text)).toEqual([
      '20 hidden knowledge anchors restored',
      '1 knowledge anchor still hidden',
      '138 branches not marked gone',
      '4 merge checks left for the next pass',
    ])
    expect(lines.map((l) => l.tone)).toEqual(['done', 'pending', 'pending', 'pending'])
    for (const line of lines) expect(line.title.length).toBeGreaterThan(0)
  })

  it('adds nothing for a measured zero', () => {
    expect(repairLines({
      anchors_readmitted: 0, anchors_undecided: 0, deletions_deferred: 0,
      content_merges_unchecked: 0,
    })).toEqual([])
  })

  it('adds nothing for an unmeasured counter either — repairsMeasured is what tells them apart', () => {
    expect(repairLines({})).toEqual([])
    expect(repairLines({ anchors_readmitted: null, deletions_deferred: 2 }).map((l) => l.text))
      .toEqual(['2 branches not marked gone'])
  })
})

describe('repairsMeasured', () => {
  it('is false only when none of the four was measured', () => {
    expect(repairsMeasured({})).toBe(false)
    expect(repairsMeasured({
      anchors_readmitted: null, anchors_undecided: null, deletions_deferred: null,
      content_merges_unchecked: null,
    })).toBe(false)
  })

  it('is true for a pass that measured zero — zero is an answer', () => {
    expect(repairsMeasured({ anchors_readmitted: 0 })).toBe(true)
    // The content phase alone may be unmeasured on a measured pass (ADR-168).
    expect(repairsMeasured({
      anchors_readmitted: 0, anchors_undecided: 0, deletions_deferred: 0,
      content_merges_unchecked: null,
    })).toBe(true)
  })
})

describe('summariseSync — the button says what its pass repaired', () => {
  const pass = (over: Partial<BranchSyncResult>): BranchSyncResult => ({
    repos_synced: 1, branches_upserted: 0, edges_written: 0, marked_deleted: 0,
    refused: [], errors: [], still_running: false, run_id: 'run-1', failed: false, failure: '',
    overlays_ordered: 0, overlays_rebuilt: 0, overlays_deferred: 0, overlays_dormant: 0,
    overlays_inactive: 0, nothing_to_sweep: false, ...over,
  })

  it('appends each repair to the sentence', () => {
    expect(summariseSync(pass({ anchors_readmitted: 20, deletions_deferred: 3 }))).toBe(
      'Read 1 repository: no branch new or changed · 20 hidden knowledge anchors restored · '
      + '3 branches not marked gone',
    )
  })

  it('says nothing more for a pass that measured nothing (control)', () => {
    expect(summariseSync(pass({}))).toBe('Read 1 repository: no branch new or changed')
  })
})
