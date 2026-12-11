/**
 * Client-side mirror of `ai_council_shared.scan_exclusions.parse_exclusions`.
 *
 * The operator types one free-form string; the server stores it verbatim and
 * canonicalises it at analysis time. Reading the same rules here is what lets
 * the form show what will actually be excluded — including the patterns that
 * are silently dropped — instead of leaving the operator to find out from an
 * analysis run an hour later.
 *
 * Keep in step with the Python side: comma and newline both separate, a
 * slash-free pattern floats to any depth, a leading `/` (or any inner slash)
 * anchors it, and `!` negation is unsupported because the downstream Ant-style
 * consumers have no re-include form.
 */

export interface ParsedExclusions {
  /** Canonical patterns, in the order typed, de-duplicated. */
  patterns: string[]
  /** Negations that were dropped — surfaced so the operator is not misled. */
  dropped: string[]
}

export function parseExclusionPatterns(raw: string): ParsedExclusions {
  const patterns: string[] = []
  const dropped: string[] = []

  for (const chunk of raw.replace(/\n/g, ',').split(',')) {
    const cleaned = chunk.trim()
    if (!cleaned) continue
    if (cleaned.startsWith('!')) {
      dropped.push(cleaned)
      continue
    }
    const body = cleaned.replace(/^\/+|\/+$/g, '')
    if (!body) continue
    const anchored = cleaned.startsWith('/') || body.includes('/')
    const canonical = anchored && !body.includes('/') ? `/${body}` : body
    if (!patterns.includes(canonical)) patterns.push(canonical)
  }

  return { patterns, dropped }
}

/** How a canonical pattern resolves, in the operator's terms. */
export function describeExclusionPattern(pattern: string): string {
  return pattern.startsWith('/')
    ? 'from the repository root'
    : pattern.includes('/')
      ? 'from the repository root'
      : 'at any depth'
}
