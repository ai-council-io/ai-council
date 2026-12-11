/**
 * Guard: every place the catalog names for an Enterprise feature is on a screen (OC-10.2).
 *
 * The catalog gives each paid feature the place where the open build says it is missing
 * (`EnterpriseFeature.place`). A place no page renders is a feature nobody hears about, and no type
 * catches it: this walks the open UI's source and requires `<EnterpriseHint place="…"` for each
 * place the catalog uses. It also holds that the open line is drawn only through `EnterpriseHint`,
 * which asks the build's extension first — a page drawing `OpenEnterpriseHint` itself would show the
 * hint in the paid build too.
 *
 * What it does not see: whether the line is reachable on the page (a hint behind a condition that is
 * never true passes here). The pages' own tests and the browser check hold that.
 */
import { describe, expect, it } from 'vitest'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join, relative, resolve } from 'node:path'
import { ENTERPRISE_FEATURES } from './catalog'

// `process.cwd()`, not `import.meta.url` — see `lib/api-errors.guard.test.ts`.
const SRC = resolve(process.cwd(), 'src')
const HINT_COMPONENT = 'features/editions/EnterpriseHint.tsx'

function sourceFiles(dir: string): string[] {
  const found: string[] = []
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry)
    if (statSync(full).isDirectory()) found.push(...sourceFiles(full))
    else if (/\.tsx?$/.test(entry) && !/\.test\.tsx?$/.test(entry)) found.push(full)
  }
  return found
}

const sources = sourceFiles(SRC).map((file) => ({
  file: relative(SRC, file),
  text: readFileSync(file, 'utf8'),
}))

/** Each place a page renders, with the files that render it. */
function renderedPlaces(): Map<string, string[]> {
  const places = new Map<string, string[]>()
  for (const { file, text } of sources) {
    for (const match of text.matchAll(/<EnterpriseHint\s+place="([^"]+)"/g)) {
      places.set(match[1], [...(places.get(match[1]) ?? []), file])
    }
  }
  return places
}

describe('Enterprise hints on the screens', () => {
  it('renders every place the catalog names', () => {
    const rendered = renderedPlaces()
    const missing = [...new Set(ENTERPRISE_FEATURES.map((feature) => feature.place))].filter(
      (place) => !rendered.has(place),
    )
    expect(missing).toEqual([])
  })

  it('renders no place the catalog does not name', () => {
    const named = new Set<string>(ENTERPRISE_FEATURES.map((feature) => feature.place))
    const unknown = [...renderedPlaces().keys()].filter((place) => !named.has(place))
    expect(unknown).toEqual([])
  })

  it("draws the open line only through EnterpriseHint, which asks the build's extension first", () => {
    const bypassing = sources
      .filter(({ file, text }) => file !== HINT_COMPONENT && /\bOpenEnterpriseHint\b/.test(text))
      .map(({ file }) => file)
    expect(bypassing).toEqual([])
  })
})
