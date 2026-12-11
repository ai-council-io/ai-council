/**
 * The chunk-size gate of the production build (ADR-122, amended by ADR-176).
 *
 * What it does NOT see, said first because the name promises more: the total a page
 * downloads. Splitting one chunk into two that always load together satisfies it and saves
 * nothing, so a split has to be judged by what loads WHEN, not by the number printed here.
 * And the engine allowance below is judged per chunk: it does not know which pages draw a
 * diagram, only that nothing on the way from an entry imports the engine statically.
 *
 * The rule:
 *
 *  - every chunk stays under the budget (`build.chunkSizeWarningLimit`, 500 kB);
 *  - except a chunk of the diagram engine that loads only when a diagram is drawn. Such a
 *    chunk is recognised by two facts the bundle states, not by its name: no entry reaches it
 *    through static imports, and one engine package makes up most of its bytes. It may grow
 *    to that package's own ceiling in `LAZY_DIAGRAM_ENGINE_CEILINGS_KB`.
 *
 * The ceilings sit about 10% above what mermaid 12.0 measured on 2026-09-28 (core 670 kB,
 * langium parser 688 kB, ELK 1469 kB), so the next engine update that grows is seen here
 * again rather than waved through. The allowance is the owner's decision of that day: the
 * modern mermaid look and the ELK layout were chosen over the 500 kB rule for these chunks.
 */

/** The fields of a Rollup output chunk the gate reads — nothing else is assumed. */
export interface BudgetChunk {
  fileName: string
  code: string
  isEntry: boolean
  imports: string[]
  modules: Record<string, { renderedLength: number }>
}

export interface BudgetOptions {
  limitKb: number
  /** Package name → the size (kB) a lazily loaded chunk dominated by it may reach. */
  lazyEngineCeilingsKb: Record<string, number>
}

export interface BudgetViolation {
  fileName: string
  sizeKb: number
  limitKb: number
  /** `budget`: the ordinary limit. `engine-ceiling`: a lazy engine chunk above its own ceiling. */
  rule: 'budget' | 'engine-ceiling'
  /** True when an entry reaches this chunk by static imports — it loads with the page. */
  reachableFromEntry: boolean
  heaviest: string
}

/** Chunks that make up at least this share of one engine package count as that engine. */
const ENGINE_DOMINANCE = 0.6

/**
 * The diagram engine's lazily loaded chunks and how large each may grow (ADR-176).
 *
 * `mermaid` is the renderer's core, `@mermaid-js/parser` the langium grammars of the newer
 * diagram types, `elkjs` the layout engine of flowcharts, class, state and ER diagrams.
 */
export const LAZY_DIAGRAM_ENGINE_CEILINGS_KB: Record<string, number> = {
  mermaid: 760,
  '@mermaid-js/parser': 760,
  elkjs: 1600,
}

/** The package a bundled module belongs to, or `app` for our own source. */
export function packageOf(moduleId: string): string {
  const match = /node_modules[\\/](?:\.pnpm[\\/][^\\/]+[\\/]node_modules[\\/])?((?:@[^\\/]+[\\/])?[^\\/]+)/.exec(moduleId)
  return match ? match[1].replace('\\', '/') : 'app'
}

/** Rendered bytes of a chunk per package, heaviest first. */
function packageShares(chunk: BudgetChunk): Array<[string, number]> {
  const byPackage = new Map<string, number>()
  for (const [id, module] of Object.entries(chunk.modules)) {
    const pkg = packageOf(id)
    byPackage.set(pkg, (byPackage.get(pkg) ?? 0) + module.renderedLength)
  }
  return [...byPackage.entries()].sort((a, b) => b[1] - a[1])
}

/** Every chunk an entry loads before anything is imported dynamically. */
function staticallyReachable(chunks: BudgetChunk[]): Set<string> {
  const byName = new Map(chunks.map((chunk) => [chunk.fileName, chunk]))
  const reached = new Set<string>()
  const queue = chunks.filter((chunk) => chunk.isEntry).map((chunk) => chunk.fileName)
  while (queue.length > 0) {
    const name = queue.pop() as string
    if (reached.has(name)) continue
    reached.add(name)
    for (const imported of byName.get(name)?.imports ?? []) queue.push(imported)
  }
  return reached
}

export function judgeChunks(chunks: BudgetChunk[], options: BudgetOptions): BudgetViolation[] {
  const reachable = staticallyReachable(chunks)
  const violations: BudgetViolation[] = []

  for (const chunk of chunks) {
    const sizeKb = chunk.code.length / 1000
    if (sizeKb <= options.limitKb) continue

    const shares = packageShares(chunk)
    const rendered = shares.reduce((sum, [, size]) => sum + size, 0) || 1
    const heaviest = shares
      .slice(0, 5)
      .map(([name, size]) => `${name} ${Math.round((100 * size) / rendered)}%`)
      .join(', ')
    const reachableFromEntry = reachable.has(chunk.fileName)

    const [dominant, dominantSize] = shares[0] ?? ['app', 0]
    const ceiling = options.lazyEngineCeilingsKb[dominant]
    const isLazyEngine =
      !reachableFromEntry && ceiling !== undefined && dominantSize / rendered >= ENGINE_DOMINANCE

    if (!isLazyEngine) {
      violations.push({ fileName: chunk.fileName, sizeKb, limitKb: options.limitKb, rule: 'budget', reachableFromEntry, heaviest })
    } else if (sizeKb > ceiling) {
      violations.push({ fileName: chunk.fileName, sizeKb, limitKb: ceiling, rule: 'engine-ceiling', reachableFromEntry, heaviest })
    }
  }
  return violations
}

/** The build error: which chunk, which rule, and what it is made of. */
export function describeViolations(violations: BudgetViolation[]): string {
  const lines = violations.map((v) => {
    const why =
      v.rule === 'engine-ceiling'
        ? `over the ${v.limitKb} kB ceiling of a lazily loaded diagram engine`
        : `over the ${v.limitKb} kB budget${v.reachableFromEntry ? ', loaded with the page by a static import' : ''}`
    return `  ${v.fileName}: ${v.sizeKb.toFixed(0)} kB ${why} — ${v.heaviest}`
  })
  return (
    `${violations.length} chunk(s) over their size limit:\n${lines.join('\n')}\n` +
    'Load it when it is needed (dynamic import(), React.lazy) rather than raising the limit. ' +
    'A diagram engine ceiling moves only with a measurement and a decision (ADR-176).'
  )
}
