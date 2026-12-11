/**
 * Colour for a flowchart that brings none of its own (ADR-176): statements appended after its
 * text that give each group a hue — its panel, its title and the nodes in it — so a reader sees
 * the parts of a system before reading a word. The accent every other node is drawn in comes
 * from the theme, not from here.
 *
 * What it does NOT do, first:
 *  - It never runs on a diagram that carries any colour of its own (`carriesColour`): an author
 *    who coloured anything chose a palette, and the two would fight. It never changes the stored
 *    text either — this is a display pass, like the others in `source.ts`.
 *  - It colours flowcharts only. Sequence, state, class and ER diagrams take the accent from the
 *    theme; their groupings (boxes, composite states) keep the neutral panel.
 *  - It reads mermaid's parse of the text, which is mermaid's internals, not its API. When that
 *    shape moves, `flowModelOf` answers null and the diagram is drawn in the accent alone — and
 *    `corpus.test.ts` goes red on the real parse, so the move is noticed, not guessed around.
 *  - Shapes are coloured only in a flowchart WITHOUT groups: a decision or a store in its own hue
 *    beside group hues would read as one more group.
 */
import { DECISION_HUE, GROUP_HUES, NESTED_PANEL_STEP, STORE_HUE, paint, paintHex } from './palette'
import { oklchToHex } from '@/lib/color'
import type { DiagramTone } from './theme'

export interface FlowGroup {
  id: string
  /** Its direct members: node ids, and the ids of the groups nested in it. */
  nodes: readonly string[]
}

export interface FlowNode {
  id: string
  /**
   * mermaid's name for the node's shape: `diamond`, `cylinder`… for the classic syntax, and the
   * name as written for `@{ shape: … }` (`diam`, `cyl`) — mermaid 12 keeps both in `type`.
   */
  shape?: string
}

export interface FlowModel {
  groups: readonly FlowGroup[]
  nodes: readonly FlowNode[]
}

/** Shape names, classic and `@{ shape: … }` alike, that mean "a decision" and "a store". */
const DECISIONS = new Set(['diamond', 'diam', 'decision', 'question', 'hexagon', 'hex', 'prepare'])
const STORES = new Set(['cylinder', 'cyl', 'database', 'db', 'lin-cyl', 'lined-cylinder', 'disk', 'h-cyl', 'das', 'horizontal-cylinder'])

const classDef = (name: string, hue: number, theme: DiagramTone) =>
  `classDef ${name} fill:${paintHex(hue, 'fill', theme)},stroke:${paintHex(hue, 'stroke', theme)},color:${paintHex(hue, 'text', theme)}`

const unknownLast = () => Number.MAX_SAFE_INTEGER

/**
 * The statements that colour this flowchart, to append after its text; empty when there is
 * nothing to colour. `positionOf` orders groups as they are read (see `subgraphPositions`); the
 * first group read takes the first hue.
 */
export function groupColours(model: FlowModel, theme: DiagramTone, positionOf: (groupId: string) => number = unknownLast): string[] {
  if (model.groups.length === 0) return shapeColours(model, theme)

  const groupIds = new Set(model.groups.map((g) => g.id))
  const parentOf = new Map<string, string>()
  for (const group of model.groups) for (const member of group.nodes) if (groupIds.has(member)) parentOf.set(member, group.id)
  const inReadingOrder = (groups: FlowGroup[]) =>
    groups
      .map((group, index) => ({ group, index }))
      .sort((a, b) => positionOf(a.group.id) - positionOf(b.group.id) || a.index - b.index)
      .map(({ group }) => group)
  const childrenOf = (id: string | undefined) => inReadingOrder(model.groups.filter((g) => parentOf.get(g.id) === id))

  // One group wrapping all the others is a frame around the system, not a part of it: it stays
  // neutral, and colour starts with the groups inside it.
  let coloured = childrenOf(undefined)
  while (coloured.length === 1 && childrenOf(coloured[0].id).length > 0) coloured = childrenOf(coloured[0].id)

  const index = new Map(coloured.map((group, i) => [group.id, i]))
  const colouredAncestor = (id: string): string | undefined => {
    let current: string | undefined = id
    while (current !== undefined && !index.has(current)) current = parentOf.get(current)
    return current
  }

  const lines = coloured.map((_, i) => classDef(`aicGroup${i}`, GROUP_HUES[i % GROUP_HUES.length], theme))
  const members = coloured.map((): string[] => [])
  const panels: string[] = []
  for (const group of model.groups) {
    const anchor = colouredAncestor(group.id)
    if (anchor === undefined) continue
    const i = index.get(anchor)!
    const hue = GROUP_HUES[i % GROUP_HUES.length]
    members[i].push(...group.nodes.filter((member) => !groupIds.has(member)))
    const panel = paint(hue, 'panel', theme)
    const fill = anchor === group.id ? panel : { ...panel, l: panel.l + NESTED_PANEL_STEP[theme] }
    panels.push(`style ${group.id} fill:${oklchToHex(fill)},stroke:${paintHex(hue, 'frame', theme)},color:${paintHex(hue, 'title', theme)}`)
  }
  members.forEach((list, i) => {
    if (list.length > 0) lines.push(`class ${list.join(',')} aicGroup${i}`)
  })
  return [...lines, ...panels]
}

/** Without groups: a decision and a store are coloured by what they are; every other node keeps the accent. */
function shapeColours(model: FlowModel, theme: DiagramTone): string[] {
  const decisions = model.nodes.filter((n) => n.shape && DECISIONS.has(n.shape)).map((n) => n.id)
  const stores = model.nodes.filter((n) => n.shape && STORES.has(n.shape)).map((n) => n.id)
  const lines: string[] = []
  if (decisions.length > 0) lines.push(classDef('aicDecision', DECISION_HUE, theme), `class ${decisions.join(',')} aicDecision`)
  if (stores.length > 0) lines.push(classDef('aicStore', STORE_HUE, theme), `class ${stores.join(',')} aicStore`)
  return lines
}

/** Where each group is opened in the text; a group it cannot find (mermaid named it) sorts last. */
export function subgraphPositions(text: string): (groupId: string) => number {
  const positions = new Map<string, number>()
  for (const match of text.matchAll(/^[ \t]*subgraph[ \t]+([^\s[("]+)/gm)) {
    if (!positions.has(match[1])) positions.set(match[1], match.index)
  }
  return (groupId) => positions.get(groupId) ?? Number.MAX_SAFE_INTEGER
}

interface ParsedFlowchartDb {
  getSubGraphs(): { id: unknown; nodes: unknown }[]
  getVertices(): Map<string, { id: unknown; type?: unknown }>
}

/**
 * The groups and nodes of a flowchart as mermaid parsed it (`mermaidAPI.getDiagramFromText`), or
 * null — for any other kind of diagram, and when the parse no longer has the shape read here.
 */
export function flowModelOf(parsed: unknown): FlowModel | null {
  if (typeof parsed !== 'object' || parsed === null) return null
  const { type, db } = parsed as { type?: unknown; db?: Partial<ParsedFlowchartDb> }
  if (typeof type !== 'string' || !type.startsWith('flowchart')) return null
  if (typeof db?.getSubGraphs !== 'function' || typeof db.getVertices !== 'function') return null
  const subgraphs = db.getSubGraphs()
  const vertices = db.getVertices()
  if (!Array.isArray(subgraphs) || !(vertices instanceof Map)) return null
  const groups = subgraphs.map((g) => ({ id: String(g.id), nodes: Array.isArray(g.nodes) ? g.nodes.map(String) : [] }))
  const nodes = [...vertices.values()].map((v) =>
    typeof v.type === 'string' ? { id: String(v.id), shape: v.type } : { id: String(v.id) },
  )
  return { groups, nodes }
}
