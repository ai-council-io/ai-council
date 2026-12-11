import { describe, expect, it } from 'vitest'
import { judgeChunks, packageOf, type BudgetChunk } from './chunk-budget'

const LIMIT_KB = 500
const CEILINGS_KB = { mermaid: 760, '@mermaid-js/parser': 760, elkjs: 1600 }

/** A module id the way pnpm lays a package out on disk, which is what Rollup reports. */
function moduleOf(pkg: string, file = 'dist/index.mjs'): string {
  if (pkg === 'app') return `/app/src/${file}`
  return `/app/node_modules/.pnpm/${pkg.replace('/', '+')}@1.0.0/node_modules/${pkg}/${file}`
}

/**
 * A chunk whose code is `kb` kilobytes, made of the given packages in the given shares.
 * Sizes are measured the way the gate measures them: `code.length / 1000`.
 */
function chunk(
  fileName: string,
  kb: number,
  shares: Record<string, number>,
  links: { isEntry?: boolean; imports?: string[] } = {},
): BudgetChunk {
  const modules: BudgetChunk['modules'] = {}
  for (const [pkg, share] of Object.entries(shares)) {
    modules[moduleOf(pkg)] = { renderedLength: Math.round(kb * 1000 * share) }
  }
  return {
    fileName,
    code: 'x'.repeat(kb * 1000),
    isEntry: links.isEntry ?? false,
    imports: links.imports ?? [],
    modules,
  }
}

const entry = (imports: string[] = []) => chunk('index.js', 300, { app: 1 }, { isEntry: true, imports })
const judge = (chunks: BudgetChunk[]) =>
  judgeChunks(chunks, { limitKb: LIMIT_KB, lazyEngineCeilingsKb: CEILINGS_KB })

describe('packageOf', () => {
  it('names a package through the pnpm store layout, scoped ones included', () => {
    expect(packageOf(moduleOf('mermaid'))).toBe('mermaid')
    expect(packageOf(moduleOf('@mermaid-js/parser'))).toBe('@mermaid-js/parser')
    expect(packageOf('/app/src/components/common/MermaidDiagram.tsx')).toBe('app')
  })
})

describe('the chunk budget', () => {
  it('passes chunks under the budget', () => {
    expect(judge([entry(), chunk('page.js', 480, { app: 1 })])).toEqual([])
  })

  it('lets a lazily loaded diagram engine grow to its own ceiling', () => {
    const verdicts = judge([
      entry(),
      chunk('mermaid.core.js', 670, { mermaid: 0.71, dompurify: 0.07, marked: 0.22 }),
      chunk('parser.js', 688, { '@mermaid-js/parser': 1 }),
      chunk('elk.js', 1469, { elkjs: 0.95, mermaid: 0.05 }),
    ])
    expect(verdicts).toEqual([])
  })

  it('refuses the engine the moment an entry reaches it by a static import', () => {
    // The ADR-122 regression: mermaid imported statically lands on every page.
    const verdicts = judge([entry(['mermaid.core.js']), chunk('mermaid.core.js', 670, { mermaid: 0.8, app: 0.2 })])
    expect(verdicts).toHaveLength(1)
    expect(verdicts[0]).toMatchObject({ fileName: 'mermaid.core.js', rule: 'budget', reachableFromEntry: true })
  })

  it('follows static imports transitively, not only the entry’s own', () => {
    const verdicts = judge([
      entry(['shell.js']),
      chunk('shell.js', 20, { app: 1 }, { imports: ['mermaid.core.js'] }),
      chunk('mermaid.core.js', 670, { mermaid: 1 }),
    ])
    expect(verdicts.map((v) => [v.fileName, v.reachableFromEntry])).toEqual([['mermaid.core.js', true]])
  })

  it('holds the engine to its ceiling, so the next growth is seen', () => {
    const verdicts = judge([entry(), chunk('elk.js', 1700, { elkjs: 1 })])
    expect(verdicts).toHaveLength(1)
    expect(verdicts[0]).toMatchObject({ fileName: 'elk.js', rule: 'engine-ceiling', limitKb: 1600 })
  })

  it('gives no allowance to a lazy chunk of any other package', () => {
    const verdicts = judge([entry(), chunk('graph.js', 600, { cytoscape: 1 })])
    expect(verdicts).toHaveLength(1)
    expect(verdicts[0]).toMatchObject({ fileName: 'graph.js', rule: 'budget', limitKb: LIMIT_KB })
  })

  it('judges a chunk the engine does not dominate by the ordinary budget', () => {
    // mermaid is the largest package here, but under the dominance share: our own code and
    // a markdown parser riding along with it are not "the engine".
    const verdicts = judge([entry(), chunk('Markdown.js', 600, { mermaid: 0.45, app: 0.35, marked: 0.2 })])
    expect(verdicts).toHaveLength(1)
    expect(verdicts[0]).toMatchObject({ rule: 'budget', limitKb: LIMIT_KB })
  })

  it('names the heaviest packages of an offending chunk', () => {
    const [verdict] = judge([entry(), chunk('graph.js', 600, { cytoscape: 0.9, app: 0.1 })])
    expect(verdict.heaviest).toBe('cytoscape 90%, app 10%')
  })
})
