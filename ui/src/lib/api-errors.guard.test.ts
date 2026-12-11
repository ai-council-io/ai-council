/**
 * Guard: a server error must never be shown to a person as its own HTTP status.
 *
 * `axios` puts "Request failed with status code 503" on `Error.message`. That
 * sentence restates the number the UI is already reacting to and throws away
 * the `detail` the gateway went to the trouble of sending. `extractApiError`
 * reads `detail` and falls back to `message` only when there is nothing better.
 *
 * This has now cost two incidents in eleven days:
 *
 *   * 2026-08-10 — the commit strip showed a bare 500 while the gateway had
 *     answered "Not logged in · Please run /login". Fixed in that one line.
 *   * 2026-08-21 — the push toast showed "Push failed: Request failed with
 *     status code 503" while the server had answered with the exact git error
 *     and the command that fixes it. The comment forbidding this was sitting
 *     sixty lines below the offending line, in the same file.
 *
 * A comment did not carry. A test does. Rather than trust the next person to
 * remember, this walks the source and fails on the pattern itself.
 */
import { describe, expect, it } from 'vitest'
import { existsSync, readFileSync, readdirSync, statSync } from 'node:fs'
import { join, relative, resolve } from 'node:path'

// `process.cwd()`, not `import.meta.url`: under vitest the module URL is the
// Vite-served path (`/src/lib/…`), so resolving against it walks to a `/src`
// that does not exist — and the guard then passes by scanning nothing.
const SRC = resolve(process.cwd(), 'src')

/**
 * Errors that never came from axios, so `extractApiError` has nothing to add.
 * Keep this list short and each entry justified — it is the only way to make
 * the guard lie.
 */
const ALLOWED = new Set([
  // The implementation of extractApiError itself.
  'lib/api-errors.ts',
  // React Router error boundary: route errors, not HTTP responses.
  'app/RouteErrorPage.tsx',
  // JSON.parse of the operator's own textarea input.
  'features/conventions/components/ConventionForm.tsx',
])

/** Individual lines that are local parse failures inside an otherwise HTTP file. */
const ALLOWED_LINES: Record<string, string[]> = {
  // `JSON.parse` of the env-var editor's textarea — no request involved.
  'features/workspace/components/DevServerModePane.tsx': ['Failed to parse env'],
  // mermaid's own failure — a renderer chunk that never arrived, a parse error naming its line,
  // a layout that could not be drawn. The diagram engine makes no request to the API.
  'lib/diagram/engine.ts': ['(${err.cause.message})'],
}

function sourceFiles(dir: string): string[] {
  const found: string[] = []
  for (const entry of readdirSync(dir)) {
    if (entry === 'node_modules' || entry === 'dist') continue
    const full = join(dir, entry)
    if (statSync(full).isDirectory()) {
      found.push(...sourceFiles(full))
    } else if (/\.tsx?$/.test(entry) && !/\.test\.tsx?$/.test(entry)) {
      found.push(full)
    }
  }
  return found
}

/** `x instanceof Error ? x.message : …` and `x instanceof Error && x.message`. */
const PATTERN = /instanceof\s+Error\s*(\?|&&)[^\n]*\.message/

describe('no raw Error.message on an API failure', () => {
  it('actually finds the source tree', () => {
    // Without this, a wrong SRC makes every assertion below vacuously true —
    // a guard reporting success while guarding nothing.
    expect(existsSync(SRC), `source root not found at ${SRC}`).toBe(true)
    expect(sourceFiles(SRC).length).toBeGreaterThan(50)
  })

  it('every axios error reaches the person through extractApiError', () => {
    const offenders: string[] = []
    for (const file of sourceFiles(SRC)) {
      const rel = relative(SRC, file)
      if (ALLOWED.has(rel)) continue
      const exemptLines = ALLOWED_LINES[rel] ?? []
      readFileSync(file, 'utf8')
        .split('\n')
        .forEach((line, i) => {
          if (!PATTERN.test(line)) return
          if (exemptLines.some((needle) => line.includes(needle))) return
          offenders.push(`${rel}:${i + 1}  ${line.trim()}`)
        })
    }
    expect(
      offenders,
      'These show the reader an HTTP status instead of the server\'s message. ' +
        "Use extractApiError(err, '<fallback>') from @/lib/api-errors. If the " +
        'error genuinely never comes from the API, add the file (or the line) ' +
        'to the allowlist in this test with a reason.',
    ).toEqual([])
  })

  it('the allowlist has no dead entries', () => {
    // An allowlist entry that no longer matches anything is a permission
    // nobody revoked — the next file to take that path inherits it silently.
    const stale = [...ALLOWED].filter((rel) => {
      if (rel === 'lib/api-errors.ts') return false // the implementation, always exempt
      try {
        return !PATTERN.test(readFileSync(join(SRC, rel), 'utf8'))
      } catch {
        return true // file is gone
      }
    })
    expect(stale, 'allowlist entries that no longer need to be there').toEqual([])
  })
})
