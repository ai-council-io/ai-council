// --------------------------------------------------------------------------- #
// token-format — what a turn spent, in tokens by kind and model, for the turn  #
// footer, the breakdown dialog and the task's budget readout.                  #
//                                                                             #
// No price: the product keeps none (owner decision 2026-10-28). The kinds stay #
// apart — any weights that would fold them into one number are a price.        #
// --------------------------------------------------------------------------- #


import type { TokenCaps } from '@/types/api'
import type { ModelTokens, TurnTokens } from '../types/chat-events'


/** The kinds a task's budget can cap, in the order they are read out. */
export const CAP_KINDS = [
  'input_tokens',
  'output_tokens',
  'cache_read_tokens',
  'cache_creation_tokens',
] as const

export type CapKind = (typeof CAP_KINDS)[number]

export type KindTotals = Record<CapKind, number>

/** How each kind is named to a person. */
export const KIND_LABELS: Record<CapKind, string> = {
  input_tokens: 'Input',
  output_tokens: 'Output',
  cache_read_tokens: 'Cache read',
  cache_creation_tokens: 'Cache write',
}

const MODEL_KINDS = [
  ...CAP_KINDS,
  'cache_creation_five_minute_tokens',
  'cache_creation_one_hour_tokens',
  'thinking_tokens',
] as const


/**
 * Compact a token count: `847`, `5.2k`, `1.2M`. One decimal place for the
 * k/M tiers, trailing `.0` trimmed (`5.0k` → `5k`).
 */
export function formatTokenCount(count: number): string {
  if (!Number.isFinite(count) || count <= 0) return '0'
  if (count < 1_000) return String(Math.round(count))
  const trim = (n: number): string => n.toFixed(1).replace(/\.0$/, '')
  if (count < 1_000_000) return `${trim(count / 1_000)}k`
  return `${trim(count / 1_000_000)}M`
}


/** The capped kinds summed over every model of a turn. */
export function kindTotals(tokens: TurnTokens): KindTotals {
  const totals: KindTotals = { input_tokens: 0, output_tokens: 0, cache_read_tokens: 0, cache_creation_tokens: 0 }
  for (const model of tokens.models) {
    for (const kind of CAP_KINDS) totals[kind] += model[kind]
  }
  return totals
}


function asRecord(value: unknown): Record<string, unknown> | null {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null
}


function count(value: unknown): number {
  return typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : 0
}


function parseModel(value: unknown): ModelTokens | null {
  const rec = asRecord(value)
  if (!rec) return null
  const model: ModelTokens = {
    model: typeof rec.model === 'string' ? rec.model : '',
    input_tokens: 0,
    output_tokens: 0,
    cache_read_tokens: 0,
    cache_creation_tokens: 0,
    cache_creation_five_minute_tokens: 0,
    cache_creation_one_hour_tokens: 0,
    thinking_tokens: 0,
  }
  for (const kind of MODEL_KINDS) model[kind] = count(rec[kind])
  return model
}


/**
 * Narrow a row's or a frame's `tokens` into `TurnTokens`, or `undefined` when the row carries none
 * (a row written before 2026-10-28). `reported` is true only when the writer said so.
 */
export function parseTurnTokens(value: unknown): TurnTokens | undefined {
  const rec = asRecord(value)
  if (!rec) return undefined
  const models = Array.isArray(rec.models)
    ? rec.models.map(parseModel).filter((m): m is ModelTokens => m !== null)
    : []
  return { reported: rec.reported === true, models }
}


/**
 * The limits a person typed, as the gateway takes them: a whole number of tokens above zero, per
 * kind; anything else is no limit for that kind. `null` when no kind has one.
 */
export function parseTokenLimits(typed: Record<CapKind, string>): TokenCaps | null {
  const caps: TokenCaps = {}
  for (const kind of CAP_KINDS) {
    const text = typed[kind].trim()
    const n = Number(text)
    if (text !== '' && Number.isInteger(n) && n > 0) caps[kind] = n
  }
  return Object.keys(caps).length > 0 ? caps : null
}
