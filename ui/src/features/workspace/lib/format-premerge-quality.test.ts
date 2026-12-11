import { describe, expect, it } from 'vitest'
import type { TaskAnalysisReportResponse, TaskAnalysisSmell } from '@/types/api'
import {
  formatPremergeQualityMarkdown,
  premergeQualityTone,
  summarizePremergeQuality,
} from './format-premerge-quality'

function smells(n: number): TaskAnalysisSmell[] {
  return Array.from({ length: n }, (_, i) => ({
    smell_type: 'GodClass',
    severity: 'major',
    category: 'design',
    description: `smell ${i}`,
    entity_fqn: `pkg.C${i}`,
    file_path: `a/${i}.py`,
  }))
}

function makeReport(d: {
  added?: number
  resolved?: number
  task?: number
  main?: number
  deltaAvailable?: boolean
}): TaskAnalysisReportResponse {
  return {
    task_id: 't1',
    status: 'completed',
    project_id: 'p1',
    head_sha: 'abc123',
    base_commit: 'def456',
    generated_at: '2026-05-30T10:00:00Z',
    computed_at: '2026-05-30T10:00:00Z',
    report: {},
    delta: {
      added: smells(d.added ?? 0),
      resolved: smells(d.resolved ?? 0),
      unchanged_count: 0,
      main_smell_count: d.main ?? 0,
      task_smell_count: d.task ?? 0,
      delta_available: d.deltaAvailable ?? true,
    },
  }
}

describe('summarizePremergeQuality', () => {
  it('returns null when no report exists', () => {
    expect(summarizePremergeQuality(null)).toBeNull()
    expect(summarizePremergeQuality(undefined)).toBeNull()
  })

  it('condenses the delta into the advisory summary', () => {
    const s = summarizePremergeQuality(makeReport({ added: 2, resolved: 1, task: 5, main: 4 }))
    expect(s).toEqual({
      introduced: 2,
      resolved: 1,
      taskSmells: 5,
      mainSmells: 4,
      deltaAvailable: true,
      computedAt: '2026-05-30T10:00:00Z',
    })
  })
})

describe('premergeQualityTone', () => {
  it('regressed when smells were introduced', () => {
    expect(premergeQualityTone(summarizePremergeQuality(makeReport({ added: 1 }))!)).toBe('regressed')
  })

  it('clean when nothing introduced (even if some resolved)', () => {
    expect(premergeQualityTone(summarizePremergeQuality(makeReport({ added: 0, resolved: 3 }))!)).toBe('clean')
  })

  it('caveat when delta vs main is unavailable', () => {
    expect(
      premergeQualityTone(summarizePremergeQuality(makeReport({ added: 9, deltaAvailable: false }))!),
    ).toBe('caveat')
  })
})

describe('formatPremergeQualityMarkdown', () => {
  it('renders a terse markdown block with the counts', () => {
    const md = formatPremergeQualityMarkdown(
      summarizePremergeQuality(makeReport({ added: 2, resolved: 1, task: 5, main: 4 }))!,
    )
    expect(md).toContain('## Pre-merge quality (AI Council)')
    expect(md).toContain('Smells on this branch: **5** (main: **4**)')
    expect(md).toContain('Introduced: **2** · Resolved: **1**')
    expect(md).not.toContain('unavailable')
  })

  it('adds a caveat line when the delta is unavailable', () => {
    const md = formatPremergeQualityMarkdown(
      summarizePremergeQuality(makeReport({ task: 3, deltaAvailable: false }))!,
    )
    expect(md).toContain('unavailable')
  })
})
