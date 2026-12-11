/// <reference types="vite/client" />
/**
 * The product must be able to REACH the code it ships (AF-245).
 *
 * Two halves of one defect class — "the code exists, the product cannot get to
 * it" — and both were live in this tree when this gate was written:
 *
 *  - `ExplorerPage.tsx`, the only page that can draw the graph around one
 *    entity, was mounted on no route at all. Dead code that reads as a feature.
 *  - `EntityDetailPanel.tsx` navigated to `/projects/:id/layers`, a route that
 *    does not exist, so "Architecture Layer" dropped the user on NotFound.
 *
 * Neither is expressible as a type or a lint, and neither failed a test: a
 * component nobody imports still compiles, and `navigate()` takes any string.
 *
 * Both sides are DERIVED, never listed. The route side is the real route table
 * out of `@/app/router`; the target side is every navigation target read out of
 * the real sources; the mounted side is the import closure of the router. A
 * gate that restated either side would be written by the same author who forgot
 * the entry, and would forget it the same way.
 */
import { isValidElement } from 'react'
import { Navigate, type RouteObject } from 'react-router'
import { byCodeUnit } from '@/lib/sort-order'

/** Stands in for an interpolated `${…}` — matches any single path segment. */
export const DYN = '§'

export const SOURCES = import.meta.glob('/src/**/*.{ts,tsx}', {
  query: '?raw',
  import: 'default',
  eager: true,
}) as Record<string, string>

/** A page may opt out of being routed, but only out loud, with a reason. */
export const NOT_ROUTED_MARKER = '@not-routed:'

// ---------------------------------------------------------------------------
// Side B — the routes that actually exist
// ---------------------------------------------------------------------------

/**
 * Every path the router can match, absolute and fully qualified.
 *
 * Layout routes carry children without a path of their own, so the prefix has
 * to travel past them rather than reset.
 */
function routeFullPath(route: RouteObject, prefix: string): string {
  const segment = route.path
  if (segment === undefined) return prefix
  let full = segment.startsWith('/') ? segment : `${prefix}/${segment}`.replace(/\/{2,}/g, '/')
  if (full.length > 1 && full.endsWith('/')) full = full.slice(0, -1)
  return full
}

export function flattenRoutePaths(routes: RouteObject[], prefix = ''): string[] {
  const out: string[] = []
  for (const route of routes) {
    const full = routeFullPath(route, prefix)
    if (route.path !== undefined) out.push(full)
    if (route.children?.length) out.push(...flattenRoutePaths(route.children, full))
  }
  return out
}

/**
 * The catch-all is excluded on purpose: `*` matches every address, so leaving
 * it in would make this gate pass on anything, including the dead `/layers`
 * link it exists to catch. That is precisely the route a broken target lands
 * on, not evidence that the target is live.
 */
export function matchableRoutePaths(routes: RouteObject[]): string[] {
  return flattenRoutePaths(routes).filter((p) => p !== '*' && !p.endsWith('/*'))
}

/**
 * Optional segments (`:name?`) may be ABSENT from the target: React Router 7 matches both
 * `/knowledge` and `/knowledge/note/abc` against one pattern, and the gate must read the same
 * table the router does. Walk the pattern — consume a segment when it fits, otherwise skip an
 * optional one. A pattern without optionals behaves exactly as the old index-by-index comparison.
 */
export function routeMatchesTarget(routePattern: string, target: string): boolean {
  const pattern = routePattern.split('/').filter(Boolean)
  const parts = target.split('/').filter(Boolean)
  const walk = (pi: number, ti: number): boolean => {
    if (pi === pattern.length) return ti === parts.length
    const segment = pattern[pi]
    const optional = segment.endsWith('?')
    const base = optional ? segment.slice(0, -1) : segment
    const consumes =
      ti < parts.length &&
      (base.startsWith(':') || parts[ti].includes(DYN) || base === parts[ti])
    if (consumes && walk(pi + 1, ti + 1)) return true
    return optional && walk(pi + 1, ti)
  }
  return walk(0, 0)
}

// ---------------------------------------------------------------------------
// Side A — the navigation targets the code actually produces
// ---------------------------------------------------------------------------

const TARGET_PATTERNS: RegExp[] = [
  /navigate\(\s*`([^`]*)`/g,
  /navigate\(\s*'([^']*)'/g,
  /navigate\(\s*"([^"]*)"/g,
  /\bto=\{\s*`([^`]*)`\s*\}/g,
  /\bto="([^"]*)"/g,
  /\bto=\{\s*'([^']*)'\s*\}/g,
  // A target held in DATA — `{ label, to: `${basePath}/code` }` rendered later as
  // <Link to={item.to}>. No call site ever carries it as a literal, which is how a dashboard tile
  // kept pointing at a retired page (ADR-114). `to:` is React Router's word for a link target;
  // what this does NOT read is a `path:` property, because this tree uses that name both for
  // absolute addresses and for suffixes appended to a project's base (the sidebar), and judging
  // the second kind as absolute would report live links as dead.
  /\bto:\s*`([^`]*)`/g,
  /\bto:\s*'([^']*)'/g,
  /\bto:\s*"([^"]*)"/g,
]

/**
 * `const basePath = `/projects/${id}`` then ``to={`${basePath}/graph`}`` is
 * still a statically known address; six of this repo's targets are written
 * that way. One level of same-file expansion turns them from "cannot tell"
 * into "checked", which is the difference between a gate and a gesture.
 */
export function expandLocalPathConsts(source: string, target: string): string {
  let out = target
  for (const match of source.matchAll(/const\s+([A-Za-z_$][\w$]*)\s*=\s*`([^`]*)`/g)) {
    out = out.split('${' + match[1] + '}').join(match[2])
  }
  return out
}

export interface TargetSite {
  file: string
  target: string
}

/**
 * Absolute, statically resolvable targets. A target that starts with an
 * interpolation or a bare segment is relative to whatever route renders it and
 * cannot be judged from here — those are returned separately and COUNTED, so
 * the gate's blind spot is visible instead of silently generous.
 */
export function collectTargets(sources: Record<string, string>): {
  resolvable: TargetSite[]
  unresolvable: TargetSite[]
} {
  const resolvable: TargetSite[] = []
  const unresolvable: TargetSite[] = []

  for (const [file, source] of Object.entries(sources)) {
    if (/\.test\.tsx?$/.test(file)) continue
    for (const pattern of TARGET_PATTERNS) {
      for (const match of source.matchAll(pattern)) {
        const expanded = expandLocalPathConsts(source, match[1])
        const withoutQuery = expanded.split('?')[0].split('#')[0]
        const target = withoutQuery.replace(/\$\{[^}]*\}/g, DYN)
        if (!target.startsWith('/')) {
          unresolvable.push({ file, target: match[1] })
          continue
        }
        resolvable.push({ file, target })
      }
    }
  }
  return { resolvable, unresolvable }
}

export function deadTargets(targets: TargetSite[], routePaths: string[]): TargetSite[] {
  return targets.filter((t) => !routePaths.some((p) => routeMatchesTarget(p, t.target)))
}

// ---------------------------------------------------------------------------
// Side A, the half text cannot reach — a relative target and its parent
// ---------------------------------------------------------------------------

export interface RedirectSite extends TargetSite {
  /** The `to` exactly as written, so the text-side report stops counting what this claimed. */
  raw: string
}

/**
 * A `<Navigate to="…">` standing as a route's own element, resolved against the
 * route that renders it.
 *
 * WHAT THIS DOES NOT DO, and the limit is structural rather than a gap to fill
 * later. A relative `to` written inside an ordinary COMPONENT resolves against
 * whichever route rendered that component, and which route that is, is a
 * render-time fact. No static parse recovers it — a TypeScript AST included: an
 * AST buys a better target STRING, never a parent. Only a target sitting IN the
 * route table has a statically knowable parent, because the table IS the
 * nesting, and that is the population claimed here.
 *
 * Three further shapes are deliberately left UNCLAIMED, so `collectTargets`
 * keeps reporting them as unjudged rather than this walk judging them wrongly:
 * a redirect wrapped in a guard (`<RequireX><Navigate/></RequireX>`), a `to`
 * that is a `Partial<Path>` object rather than a string, and a `to` containing
 * `..` — React Router pops ROUTE segments there, not URL segments, and the two
 * differ the moment a route's `path` carries more than one segment.
 */
export function redirectTargets(
  routes: RouteObject[],
  file: string,
  prefix = '',
): RedirectSite[] {
  const out: RedirectSite[] = []
  for (const route of routes) {
    const full = routeFullPath(route, prefix)
    const element = route.element
    if (isValidElement(element) && element.type === Navigate) {
      const to = (element.props as { to?: unknown }).to
      if (typeof to === 'string') {
        const path = to.split('?')[0].split('#')[0]
        const withDyn = path.replace(/\$\{[^}]*\}/g, DYN)
        if (withDyn.startsWith('/')) {
          out.push({ file, raw: to, target: withDyn })
        } else if (withDyn !== '' && !withDyn.split('/').includes('..')) {
          out.push({ file, raw: to, target: `${full}/${withDyn}`.replace(/\/{2,}/g, '/') })
        }
      }
    }
    if (route.children?.length) out.push(...redirectTargets(route.children, file, full))
  }
  return out
}

// ---------------------------------------------------------------------------
// The mirror — a page the product cannot reach at all
// ---------------------------------------------------------------------------

function resolveRelative(fromFile: string, spec: string): string {
  const parts = fromFile.split('/').slice(0, -1).filter(Boolean)
  for (const piece of spec.split('/')) {
    if (piece === '' || piece === '.') continue
    if (piece === '..') parts.pop()
    else parts.push(piece)
  }
  return '/' + parts.join('/')
}

export function resolveSpecifier(
  spec: string,
  fromFile: string,
  sources: Record<string, string>,
): string | null {
  let base: string
  if (spec.startsWith('@/')) base = '/src/' + spec.slice(2)
  else if (spec.startsWith('.')) base = resolveRelative(fromFile, spec)
  else return null // a package, not our tree
  for (const candidate of [base, `${base}.ts`, `${base}.tsx`, `${base}/index.ts`, `${base}/index.tsx`]) {
    if (candidate in sources) return candidate
  }
  return null
}

/**
 * Every module the router can pull in, statically or lazily. Reachability —
 * not "is it named in the route table" — is the right predicate: the defect is
 * that the product cannot get to the code, and an index re-export
 * (`import('@/features/branches')`) is a perfectly good way for it to.
 */
export function importClosure(entry: string, sources: Record<string, string>): Set<string> {
  const seen = new Set<string>()
  const queue = [entry]
  while (queue.length > 0) {
    const file = queue.pop()!
    if (seen.has(file)) continue
    seen.add(file)
    const source = sources[file]
    if (!source) continue
    for (const match of source.matchAll(/(?:from\s*|import\s*\(\s*)['"`]([^'"`]+)['"`]/g)) {
      const resolved = resolveSpecifier(match[1], file, sources)
      if (resolved && !seen.has(resolved)) queue.push(resolved)
    }
  }
  return seen
}

export function orphanPages(sources: Record<string, string>, reachable: Set<string>): string[] {
  return Object.keys(sources)
    .filter((f) => /^\/src\/features\/.*Page\.tsx$/.test(f) && !/\.test\.tsx$/.test(f))
    .filter((f) => !reachable.has(f))
    .filter((f) => !sources[f].includes(NOT_ROUTED_MARKER))
    // A gate's failure message: it must read the same on every machine.
    .sort(byCodeUnit)
}

// ---------------------------------------------------------------------------
