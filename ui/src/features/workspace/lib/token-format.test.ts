import { describe, expect, it } from 'vitest'
import { CAP_KINDS, formatTokenCount, kindTotals, parseTokenLimits, parseTurnTokens } from './token-format'


describe('parseTurnTokens', () => {
  it('reads the row shape the server writes, every kind, per model', () => {
    // The shape of `ai_council_shared.prompt_events.tokens_payload`.
    const tokens = parseTurnTokens({
      reported: true,
      models: [{
        model: 'claude-sonnet-5-5', input_tokens: 3, output_tokens: 9, cache_read_tokens: 100,
        cache_creation_tokens: 20, cache_creation_five_minute_tokens: 0, cache_creation_one_hour_tokens: 20,
        thinking_tokens: 4,
      }],
    })
    expect(tokens?.reported).toBe(true)
    expect(tokens?.models[0]).toMatchObject({ model: 'claude-sonnet-5-5', output_tokens: 9, thinking_tokens: 4 })
  })

  it('keeps "not reported" apart from a measured zero and a row with no tokens at all', () => {
    expect(parseTurnTokens({ reported: false, models: [] })).toEqual({ reported: false, models: [] })
    expect(parseTurnTokens({ reported: true, models: [] })).toEqual({ reported: true, models: [] })
    expect(parseTurnTokens(undefined)).toBeUndefined()
    expect(parseTurnTokens(null)).toBeUndefined()
  })

  it('never counts a malformed figure', () => {
    const tokens = parseTurnTokens({ reported: true, models: [{ model: 'm', output_tokens: -5, input_tokens: 'x' }, 7] })
    expect(tokens?.models).toHaveLength(1)
    expect(tokens?.models[0].output_tokens).toBe(0)
    expect(tokens?.models[0].input_tokens).toBe(0)
  })
})


describe('kindTotals', () => {
  it('sums each kind over every model and never folds kinds together', () => {
    const tokens = parseTurnTokens({
      reported: true,
      models: [{ model: 'a', output_tokens: 10, cache_read_tokens: 5 }, { model: 'b', output_tokens: 1 }],
    })
    expect(kindTotals(tokens!)).toEqual({ input_tokens: 0, output_tokens: 11, cache_read_tokens: 5, cache_creation_tokens: 0 })
    expect(Object.keys(kindTotals(tokens!))).toEqual([...CAP_KINDS])
  })
})


describe('parseTokenLimits', () => {
  const none = { input_tokens: '', output_tokens: '', cache_read_tokens: '', cache_creation_tokens: '' }

  it('takes whole positive tokens per kind, and nothing else', () => {
    expect(parseTokenLimits({ ...none, output_tokens: '100000', input_tokens: ' 50 ' })).toEqual({
      output_tokens: 100000, input_tokens: 50,
    })
    expect(parseTokenLimits({ ...none, output_tokens: '2.5', cache_read_tokens: '-1', input_tokens: '0' })).toBeNull()
    expect(parseTokenLimits(none)).toBeNull()
  })
})


describe('formatTokenCount', () => {
  it('compacts without inventing precision', () => {
    expect(formatTokenCount(847)).toBe('847')
    expect(formatTokenCount(5_000)).toBe('5k')
    expect(formatTokenCount(98_800)).toBe('98.8k')
    expect(formatTokenCount(1_200_000)).toBe('1.2M')
    expect(formatTokenCount(0)).toBe('0')
  })
})
