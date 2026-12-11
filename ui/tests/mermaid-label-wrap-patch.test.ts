/**
 * `patches/mermaid@12.0.0.patch` is load-bearing (ADR-176), and this is what holds it.
 *
 * mermaid decides whether an HTML label wraps by comparing its measured width with the wrapping
 * width EXACTLY. At a fractional device pixel ratio — browser zoom 110%, OS scaling 125% — the
 * measured width of a label clamped at 240 px reads 239.99998, the comparison fails, and every
 * long label is drawn on one line and clipped by its box. Measured in Chrome on the knowledge
 * page, 2026-09-28: 8 of 9 labels of one diagram cut off.
 *
 * The check reads the build the app actually loads — the file mermaid's own `exports` hand to
 * a bundler — so a patch that silently stops applying, or a build path that moves, fails here.
 * What it does not do: prove the wrap in a browser. jsdom lays nothing out; the screenshot did.
 */
import { readdirSync, readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

const MERMAID = join(dirname(fileURLToPath(import.meta.url)), '..', 'node_modules', 'mermaid')

function loadedBuild(): string[] {
  const pkg = JSON.parse(readFileSync(join(MERMAID, 'package.json'), 'utf8'))
  const entry: string = pkg.exports['.'].import // what Vite resolves `import('mermaid')` to
  const entryFile = join(MERMAID, entry)
  // The entry's chunks live beside it, in a directory named after it.
  const chunkDir = join(dirname(entryFile), 'chunks', entry.split('/').pop()!.replace(/\.mjs$/, ''))
  return [entryFile, ...readdirSync(chunkDir).filter((f) => f.endsWith('.mjs')).map((f) => join(chunkDir, f))]
}

describe('the label-wrap patch on mermaid', () => {
  const files = loadedBuild()
  const sources = files.map((file) => readFileSync(file, 'utf8'))

  it('reads the build the app loads', () => {
    expect(files[0]).toMatch(/mermaid\.core\.mjs$/)
    expect(sources.some((s) => s.includes('async function addHtmlSpan'))).toBe(true)
  })

  it('leaves no exact comparison deciding whether a label wraps', () => {
    const exact = sources.filter((s) => /bbox\.width === width\b/.test(s))
    expect(exact, 'mermaid compares the measured label width exactly again — is patches/mermaid@*.patch applied?').toEqual([])
  })

  it('compares with a tolerance instead', () => {
    const tolerant = sources.filter((s) => s.includes('Math.abs(bbox.width - width) < 0.5'))
    expect(tolerant).toHaveLength(1)
  })
})
