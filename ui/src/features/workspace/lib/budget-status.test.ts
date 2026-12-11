import { describe, expect, it } from 'vitest'
import type { TaskTokenSummary } from '@/types/api'
import { computeBudgetStatus } from './budget-status'


function summary(over: Partial<TaskTokenSummary> = {}): TaskTokenSummary {
  return {
    input_tokens: 500,
    output_tokens: 9_000,
    cache_read_tokens: 2_000_000,
    cache_creation_tokens: 50_000,
    turns_with_tokens: 3,
    turns_without_tokens: 0,
    token_caps: {},
    ...over,
  }
}


describe('computeBudgetStatus', () => {
  it('is "none" until the summary arrives and while the task has no limit', () => {
    expect(computeBudgetStatus(undefined).level).toBe('none')
    expect(computeBudgetStatus(summary()).level).toBe('none')
    expect(computeBudgetStatus(summary({ token_caps: { output_tokens: 0 } })).level).toBe('none')
  })

  it('reads only the kinds that carry a limit, in reading order', () => {
    const status = computeBudgetStatus(summary({ token_caps: { cache_read_tokens: 10_000_000, input_tokens: 1_000 } }))
    expect(status.kinds.map((k) => k.kind)).toEqual(['input_tokens', 'cache_read_tokens'])
    expect(status.kinds[0]).toMatchObject({ cap: 1_000, spent: 500, level: 'ok' })
    expect(status.level).toBe('ok')
  })

  it('warns at 80% of a limit', () => {
    expect(computeBudgetStatus(summary({ token_caps: { output_tokens: 11_000 } })).level).toBe('warning')
  })

  it('is exceeded once ANY limit is reached, the others notwithstanding', () => {
    const status = computeBudgetStatus(summary({ token_caps: { output_tokens: 9_000, input_tokens: 1_000_000 } }))
    expect(status.level).toBe('exceeded')
    expect(status.kinds.find((k) => k.kind === 'output_tokens')?.level).toBe('exceeded')
    expect(status.kinds.find((k) => k.kind === 'input_tokens')?.level).toBe('ok')
  })

  it('carries the turns nobody measured, so the readout can say the figures are a lower bound', () => {
    const status = computeBudgetStatus(summary({ token_caps: { output_tokens: 100_000 }, turns_without_tokens: 2 }))
    expect(status.unmeasuredTurns).toBe(2)
  })
})
