/**
 * Guard: a project's working page fills the width the shell gives it — it is not a column in the middle.
 *
 * 2026-12-07, the owner (DF-D5): "Our pages are full width. This one sits in the middle. We should keep to
 * one style." The Defects page had been boxed in `mx-auto max-w-7xl` by its own author's
 * taste, beside Quality, Tickets, Conventions and Knowledge, which span the width; Knowledge review was boxed
 * in `max-w-4xl` the same way. Settings and administration pages are forms and stay centred — they are not
 * under `/projects/:id/` (project settings are, under `/settings`, and are left out).
 *
 * The population is read from `router.tsx`, not listed here: every route whose path starts `/projects/:id`
 * and is not a settings route, the `*Page` components its element mounts, and the files their `lazy` imports
 * name. A page added to the router is judged without anyone remembering this file.
 *
 * What it does not see: a page imported without `lazy(() => import('@/…'))` (a folder is followed through its
 * `index.ts` re-export); a width boxed by other classes
 * than `mx-auto` with `max-w-<n>xl` on one element (say a `container` class, or a fixed `w-[1200px]`); a
 * box drawn by a child component in another file. It reads source text, not what renders — the look is
 * judged in Chrome (`ui-changes-must-be-verified-visually-in-chrome`).
 */
import { describe, expect, it } from 'vitest'
import { existsSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'

// `process.cwd()`, not `import.meta.url` — see `lib/api-errors.guard.test.ts`.
const SRC = resolve(process.cwd(), 'src')
const ROUTER = readFileSync(resolve(SRC, 'app', 'router.tsx'), 'utf8')

/** A centred column: one class list holding both `mx-auto` and a `max-w-<n>xl`. */
const CENTRED = /className="[^"]*\bmx-auto\b[^"]*\bmax-w-\d?xl\b[^"]*"|className="[^"]*\bmax-w-\d?xl\b[^"]*\bmx-auto\b[^"]*"/

/**
 * Pages whose centred column is not the page. Each says why; a page is added here only with a reason a
 * reviewer can check in its file.
 */
const READING_COLUMN: Record<string, string> = {
  ChatPage:
    'the conversation pane spans the width; only the transcript inside it is a reading column of prose (max-w-4xl)',
}

/** The file a module path names: itself, or — for a folder — the file its `index.ts` re-exports `name` from. */
function moduleFile(path: string, name: string): string | undefined {
  const own = resolve(SRC, `${path}.tsx`)
  if (existsSync(own)) return own
  const index = resolve(SRC, path, 'index.ts')
  if (!existsSync(index)) return undefined
  const from = readFileSync(index, 'utf8').match(new RegExp(`export \\{[^}]*\\b${name}\\b[^}]*\\} from '\\.\\/([^']+)'`))
  return from ? moduleFile(`${path}/${from[1]}`, name) : undefined
}

/** `Name` → the file its `lazy(() => import('@/…'))` names. */
function lazyFiles(): Map<string, string> {
  const files = new Map<string, string>()
  const pattern = /const (\w+) = lazy\(\s*\(\) =>\s*import\('@\/([^']+)'\)/g
  for (const [, name, path] of ROUTER.matchAll(pattern)) {
    const file = moduleFile(path, name)
    if (file) files.set(name, file)
  }
  return files
}

/** The `*Page` components mounted by routes under `/projects/:id`, project settings left out. */
function projectPages(): string[] {
  const pages = new Set<string>()
  const routes = ROUTER.split(/\bpath: '/).slice(1)
  for (const route of routes) {
    const path = route.slice(0, route.indexOf("'"))
    if (!path.startsWith('/projects/:id') || path.includes('/settings')) continue
    // The text up to the next `path:` is this route's element; a page it mounts is named there.
    for (const [, name] of route.matchAll(/<(\w+Page)\b/g)) pages.add(name)
  }
  return [...pages].sort()
}

describe('a project working page spans the width', () => {
  const files = lazyFiles()
  const pages = projectPages()

  it('finds the project pages in the router', () => {
    // The pages this rule was written about must be in the population, or the walk has gone blind.
    for (const known of ['DefectsPage', 'QualityPage', 'KnowledgeReviewPage', 'TicketsPage']) {
      expect(pages, `${known} is a route under /projects/:id`).toContain(known)
    }
    for (const page of pages) expect(files.get(page), `${page} is imported lazily from @/…`).toBeDefined()
  })

  it('draws no page of a project as a centred column', () => {
    const centred = pages
      .filter((page) => !(page in READING_COLUMN))
      .filter((page) => CENTRED.test(readFileSync(files.get(page)!, 'utf8')))
    expect(
      centred,
      'these project pages box themselves in `mx-auto max-w-*`; a working page spans the width (p-4 lg:p-6)',
    ).toEqual([])
  })

  it('reads a centred column where there is one — the control', () => {
    expect(CENTRED.test('<div className="mx-auto flex max-w-7xl flex-col gap-5 p-4 lg:p-6">')).toBe(true)
    expect(CENTRED.test('<div className="flex flex-col gap-3 p-4 sm:gap-5 lg:p-6">')).toBe(false)
    expect(CENTRED.test('<p className="max-w-prose text-sm">')).toBe(false)
  })

  it('keeps the reading-column exceptions to pages that are still routed', () => {
    for (const page of Object.keys(READING_COLUMN)) expect(pages).toContain(page)
  })
})
