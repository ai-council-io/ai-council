/**
 * Guard: a search field is `SearchInput`, never a magnifier laid over an input by hand.
 *
 * 2026-10-13: the owner asked why the Knowledge search had no button to clear it. None of the
 * nine search fields of the app had one — each was the same three lines (a `Search` icon placed
 * `absolute` over an `Input`) copied by hand, so a person who typed a search could only take it
 * back key by key, and the next copy would have lacked the button too. `SearchInput` carries the
 * clear button and Escape once; this walks the source and fails on the hand-built shape itself.
 *
 * What it does not see: a field drawn without the lucide magnifier, or with the icon positioned
 * some other way than `absolute` (the header search is a flex shell and uses `ClearSearchButton`
 * directly). It reads the source text, not the rendered tree.
 */
import { describe, expect, it } from 'vitest'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join, relative, resolve } from 'node:path'

// `process.cwd()`, not `import.meta.url` — see `lib/api-errors.guard.test.ts`.
const SRC = resolve(process.cwd(), 'src')

/** The one place the magnifier sits inside the field. */
const ALLOWED = new Set(['components/common/SearchInput.tsx'])

function sourceFiles(dir: string): string[] {
  const found: string[] = []
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry)
    if (statSync(full).isDirectory()) found.push(...sourceFiles(full))
    else if (entry.endsWith('.tsx') && !/\.test\.tsx$/.test(entry)) found.push(full)
  }
  return found
}

/** The names this file gives lucide's magnifier — `Search`, `SearchIcon`, or an alias of either. */
function magnifierNames(source: string): string[] {
  const names: string[] = []
  for (const [, specifiers] of source.matchAll(/import\s*\{([^}]*)\}\s*from\s*['"]lucide-react['"]/g)) {
    for (const raw of specifiers.split(',')) {
      const [imported, local] = raw.trim().split(/\s+as\s+/)
      if (imported === 'Search' || imported === 'SearchIcon') names.push(local ?? imported)
    }
  }
  return names
}

/** Lines where a magnifier is placed `absolute` — over a field, which is what `SearchInput` is for. */
function handBuiltSearchFields(source: string): number[] {
  const lines: number[] = []
  for (const name of magnifierNames(source)) {
    const element = new RegExp(`<${name}\\b[^>]*\\babsolute\\b`, 'g')
    for (const match of source.matchAll(element)) {
      lines.push(source.slice(0, match.index).split('\n').length)
    }
  }
  return lines.sort((a, b) => a - b)
}

describe('every search field is SearchInput', () => {
  it('recognises the hand-built shape it forbids (control)', () => {
    const handBuilt = [
      "import { Search as Magnifier, X } from 'lucide-react'",
      '<div className="relative">',
      '  <Magnifier className="absolute left-2.5 top-1/2 h-3.5 w-3.5" />',
      '  <Input value={q} onChange={(e) => setQ(e.target.value)} className="pl-8" />',
      '</div>',
    ].join('\n')
    expect(handBuiltSearchFields(handBuilt)).toEqual([3])
    // A magnifier on a button is not a field.
    expect(handBuiltSearchFields("import { Search } from 'lucide-react'\n<Search className=\"h-3.5 w-3.5\" />")).toEqual([])
  })

  it('finds no magnifier laid over an input outside SearchInput', () => {
    const files = sourceFiles(SRC)
    expect(files.length).toBeGreaterThan(100)
    const offenders = files.flatMap((file) => {
      const rel = relative(SRC, file)
      if (ALLOWED.has(rel)) return []
      return handBuiltSearchFields(readFileSync(file, 'utf8')).map((line) => `${rel}:${line}`)
    })
    expect(offenders, 'build the field with SearchInput — it carries the clear button and Escape').toEqual([])
  })
})
