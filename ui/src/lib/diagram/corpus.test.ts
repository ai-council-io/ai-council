/**
 * The display passes must never break a diagram that parses, checked with the REAL mermaid
 * (no mock) on real diagrams from this project's knowledge base, in both themes.
 *
 * Why it matters: the diagram-validator judges the STORED text (ADR-054), and the UI draws a
 * PREPARED one. If a pass could turn a valid diagram into an invalid one, the validator would
 * wave through a diagram the UI cannot draw — exactly the gap ADR-054 closed.
 *
 * What it does not do: parsing is not drawing. jsdom lays nothing out, so a layout failure
 * (ELK) is out of reach here; the whole base was drawn in a real browser once (ADR-176) and the
 * engine falls back to dagre on such a failure. The fixture carries this project's diagrams
 * only — other installations' texts are not ours to copy into the repository.
 */
import { beforeAll, describe, expect, it } from 'vitest'
import type { Mermaid } from 'mermaid'
import diagrams from './__fixtures__/knowledge-diagrams.json'
import { carriesColour, prepareSource } from './source'
import { flowModelOf, groupColours, subgraphPositions } from './groups'

/** A frame around two groups, one nested group, and the ids and shapes that are easy to get wrong. */
const FRAMED = `flowchart TB
  subgraph SYS["System"]
    subgraph API["api"]
      gw_1["gateway"] --> auth-svc["auth"]
    end
    subgraph DATA["data"]
      db1[("postgres")]
      cache{{"cache?"}}
      subgraph COLD["cold storage"]
        s3[("archive")]
      end
    end
    loose["in the frame only"]
  end
  user(("user")) --> gw_1
  auth-svc --> db1
  cache -->|miss| db1
  db1 --> s3`

/** No groups: what a node IS decides its colour. */
const SHAPES = `flowchart LR
  START(["request"]) --> ASK{"cached?"}
  ASK -->|yes| DONE["answer"]
  ASK -->|no| DB[("database")]
  DB --> Q@{ shape: diam, label: "fresh?" }
  Q -->|no| ARC@{ shape: cyl, label: "archive" }`

/** Diagram kinds the base does not hold yet, but AI chat answers draw. */
const SYNTHETIC = [
  {
    why: 'class diagram with generics written in angle brackets',
    chart: 'classDiagram\n  class Repository {\n    +List<Entity> findAll()\n    +save(Entity e) void\n  }\n  <<interface>> Repository\n  Repository <|.. Neo4jRepository',
  },
  {
    why: 'entity relationship',
    chart: 'erDiagram\n  PROJECT ||--o{ KNOWLEDGE_ENTRY : holds\n  KNOWLEDGE_ENTRY {\n    string fqn PK\n    string title\n  }\n  style PROJECT fill:#fde68a',
  },
  {
    why: 'state diagram',
    chart: 'stateDiagram-v2\n  [*] --> Queued\n  Queued --> Analyzing : picked up\n  Analyzing --> Failed : error <cause>\n  Failed --> Queued : retry\n  classDef bad fill:#7f1d1d,color:#fee2e2\n  class Failed bad',
  },
  { why: 'pie', chart: 'pie title Findings\n  "critical" : 12\n  "major" : 48\n  "minor" : 131' },
  { why: 'mind map', chart: 'mindmap\n  root((AI Council))\n    Analysis\n      Parser\n    Knowledge\n      Diagrams' },
  { why: 'uncoloured flowchart: a frame around nested groups, ids with - and _', chart: FRAMED },
  { why: 'uncoloured flowchart without groups: decisions and stores, old and new shape syntax', chart: SHAPES },
]

const CASES = [...diagrams.map((d) => ({ why: `${d.why}: ${d.title}`, chart: d.chart })), ...SYNTHETIC]

let mermaid: Mermaid

beforeAll(async () => {
  mermaid = (await import('mermaid')).default
  mermaid.initialize({ startOnLoad: false, securityLevel: 'strict' })
}, 60_000)

describe('the display passes on real diagrams', () => {
  it('has real diagrams to check, and the passes change some of them', () => {
    expect(diagrams.length).toBeGreaterThanOrEqual(40)
    const changed = diagrams.filter((d) => prepareSource(d.chart, 'dark') !== d.chart)
    expect(changed.length).toBeGreaterThanOrEqual(25)
  })

  it('can tell a broken diagram from a good one — the instrument is able to say no', async () => {
    await expect(mermaid.parse('flowchart TD\n  A -->')).rejects.toThrow()
    await expect(mermaid.parse('flowchart TD\n  A --> B')).resolves.toBeTruthy()
  })

  it.each(CASES)('$why still parses after the passes, in both themes', async ({ chart }) => {
    await mermaid.parse(chart) // the stored text is valid to begin with …
    for (const tone of ['light', 'dark'] as const) {
      await expect(mermaid.parse(prepareSource(chart, tone)), tone).resolves.toBeTruthy() // … and stays so
    }
  })
})

/** The colours of ours a diagram would be drawn with, computed through the REAL parse. */
async function coloursFor(chart: string, tone: 'light' | 'dark') {
  const text = prepareSource(chart, tone)
  const model = flowModelOf(await mermaid.mermaidAPI.getDiagramFromText(text))
  return { text, model, lines: model ? groupColours(model, tone, subgraphPositions(text)) : [] }
}

describe('colours of our own, for a diagram that brings none', () => {
  // The colouring reads mermaid's parse result, which is mermaid's internals rather than its
  // API. These cases are what notices the day a mermaid release moves them.
  it('reads the groups of a real flowchart from the parse', async () => {
    const { model, lines } = await coloursFor(FRAMED, 'light')
    expect(model?.groups.map((g) => g.id).sort()).toEqual(['API', 'COLD', 'DATA', 'SYS'])
    // SYS wraps everything: a frame, left neutral; colour starts with API and DATA.
    expect(lines.some((l) => l.startsWith('style SYS '))).toBe(false)
    expect(lines.filter((l) => /^style (API|DATA|COLD) /.test(l))).toHaveLength(3)
    const classed = lines.filter((l) => l.startsWith('class ')).flatMap((l) => l.split(' ')[1].split(','))
    expect(classed.sort()).toEqual(['auth-svc', 'cache', 'db1', 'gw_1', 's3'])
  })

  it('reads the shapes of a real flowchart from the parse, in either syntax', async () => {
    const { lines } = await coloursFor(SHAPES, 'light')
    const classed = lines.filter((l) => l.startsWith('class ')).flatMap((l) => l.split(' ')[1].split(','))
    expect(classed.sort()).toEqual(['ARC', 'ASK', 'DB', 'Q'])
  })

  it('colours some of the real diagrams, not none of them', async () => {
    const plain = diagrams.filter((d) => !carriesColour(d.chart) && /^\s*(flowchart|graph)\b/.test(d.chart))
    expect(plain.length).toBeGreaterThanOrEqual(5)
    let coloured = 0
    for (const d of plain) if ((await coloursFor(d.chart, 'light')).lines.length > 0) coloured++
    expect(coloured).toBeGreaterThanOrEqual(4)
  })

  it.each(CASES.filter((c) => !carriesColour(c.chart)))('$why still parses with them, in both themes', async ({ chart }) => {
    for (const tone of ['light', 'dark'] as const) {
      const { text, lines } = await coloursFor(chart, tone)
      const painted = lines.length > 0 ? `${text}\n${lines.join('\n')}` : text
      await expect(mermaid.parse(painted), tone).resolves.toBeTruthy()
    }
  })
})
