/**
 * Guard: the workspace speaks the app's own visual language, not a console of its own.
 *
 * 2026-10-21: the owner said the workspace looked like a different product. It did, on purpose:
 * an early decision (T4.7.b) gave it a "developer console" vocabulary — monospace capitals with
 * wide letter-spacing, numbered labels such as "· 01 / chat", a gradient hairline over every
 * header — about 330 places in 35 files, beside an app that speaks in its shared components
 * (`Card`, `Badge`, `Button`, `Tabs`, `EmptyState`) and sentence-case text. The workspace was
 * rewritten in that language; this walks its source and fails on the console's signatures, so
 * the next copied line cannot bring them back one at a time.
 *
 * What it does not see: anything outside `src/features/workspace`; a console look built from
 * other classes than the three signatures below (say `uppercase` with `tracking-widest`); and
 * how anything RENDERS — it reads source text. Layout and overflow are measured in a browser by
 * `ui/e2e/mobile.spec.ts` and `ui/e2e/workspace-lists.spec.ts`.
 */
import { describe, expect, it } from 'vitest'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join, relative, resolve } from 'node:path'

// `process.cwd()`, not `import.meta.url` — see `lib/api-errors.guard.test.ts`.
const SRC = resolve(process.cwd(), 'src')
const WORKSPACE = join(SRC, 'features', 'workspace')

const SIGNATURES: { name: string; pattern: RegExp }[] = [
  // `tracking-[0.18em]`, `tracking-[0.22em]` … — the wide letter-spacing of the console labels.
  { name: 'arbitrary letter-spacing', pattern: /tracking-\[0\.\d+em\]/g },
  // The hairline drawn over every console header.
  { name: 'gradient hairline', pattern: /bg-gradient-to-r\s+from-foreground/g },
  // "· 01 / chat", "02 / files & commit" — numbered labels on things that are not a sequence.
  { name: 'numbered label', pattern: /\b0[1-9] \/ [a-z]/g },
]

function sourceFiles(dir: string): string[] {
  const found: string[] = []
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry)
    if (statSync(full).isDirectory()) found.push(...sourceFiles(full))
    else if (/\.tsx?$/.test(entry) && !/\.test\.tsx?$/.test(entry)) found.push(full)
  }
  return found
}

function consoleSignatures(source: string): string[] {
  const found: string[] = []
  for (const { name, pattern } of SIGNATURES) {
    for (const match of source.matchAll(pattern)) {
      found.push(`${source.slice(0, match.index).split('\n').length}: ${name}`)
    }
  }
  return found
}

describe('the workspace speaks the app language', () => {
  it('recognises each console signature it forbids (control)', () => {
    const consoleLook = [
      '<div className="h-0.5 bg-gradient-to-r from-foreground/40 via-foreground" />',
      '<span className="font-mono text-[10px] uppercase tracking-[0.22em]">· 01 / chat</span>',
    ].join('\n')
    expect(consoleSignatures(consoleLook)).toEqual([
      '2: arbitrary letter-spacing',
      '1: gradient hairline',
      '2: numbered label',
    ])
    // The app's own spellings pass.
    expect(
      consoleSignatures('<h1 className="text-2xl font-bold tracking-tight">Workspace</h1>'),
    ).toEqual([])
  })

  it('finds no console signature in the workspace source', () => {
    const files = sourceFiles(WORKSPACE)
    expect(files.length).toBeGreaterThan(50)
    const offenders = files.flatMap((file) =>
      consoleSignatures(readFileSync(file, 'utf8')).map((hit) => `${relative(SRC, file)}:${hit}`),
    )
    expect(
      offenders,
      'use the shared components and sentence-case text the rest of the app uses',
    ).toEqual([])
  })
})
