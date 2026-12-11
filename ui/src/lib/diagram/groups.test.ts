import { describe, expect, it } from 'vitest'
import { flowModelOf, groupColours, subgraphPositions, type FlowModel } from './groups'
import { DECISION_HUE, GROUP_HUES, STORE_HUE, paintHex } from './palette'

/** The statements, split by what they do. */
function read(lines: string[]) {
  const classDefs = new Map<string, string>()
  const members = new Map<string, string[]>()
  const panels = new Map<string, string>()
  for (const line of lines) {
    let m = /^classDef (\S+) (.+)$/.exec(line)
    if (m) {
      classDefs.set(m[1], m[2])
      continue
    }
    m = /^class (\S+) (\S+)$/.exec(line)
    if (m) {
      members.set(m[2], [...(members.get(m[2]) ?? []), ...m[1].split(',')])
      continue
    }
    m = /^style (\S+) (.+)$/.exec(line)
    if (m) {
      panels.set(m[1], m[2])
      continue
    }
    throw new Error(`unexpected statement: ${line}`)
  }
  /** The fill a node ends up with, or undefined when it is left to the theme. */
  const fillOf = (node: string) => {
    for (const [cls, list] of members) if (list.includes(node)) return /fill:(#[0-9a-f]{6})/.exec(classDefs.get(cls)!)?.[1]
    return undefined
  }
  return { classDefs, members, panels, fillOf }
}

const at = (order: string[]) => (id: string) => {
  const i = order.indexOf(id)
  return i < 0 ? Number.MAX_SAFE_INTEGER : i
}

describe('groupColours', () => {
  const twoGroups: FlowModel = {
    groups: [
      { id: 'HOOKS', nodes: ['FETCH', 'MATH'] },
      { id: 'GW', nodes: ['OWN', 'MODEL'] },
    ],
    nodes: ['FETCH', 'MATH', 'OWN', 'MODEL', 'STORE'].map((id) => ({ id })),
  }

  it('gives each group a hue of its own, its nodes and its panel alike, in reading order', () => {
    const { fillOf, panels } = read(groupColours(twoGroups, 'light', at(['GW', 'HOOKS'])))
    // GW is read first, so it takes the first hue even though mermaid listed HOOKS first.
    expect(fillOf('OWN')).toBe(paintHex(GROUP_HUES[0], 'fill', 'light'))
    expect(fillOf('MODEL')).toBe(paintHex(GROUP_HUES[0], 'fill', 'light'))
    expect(fillOf('FETCH')).toBe(paintHex(GROUP_HUES[1], 'fill', 'light'))
    expect(panels.get('GW')).toContain(`fill:${paintHex(GROUP_HUES[0], 'panel', 'light')}`)
    expect(panels.get('GW')).toContain(`color:${paintHex(GROUP_HUES[0], 'title', 'light')}`)
    expect(panels.get('HOOKS')).toContain(`stroke:${paintHex(GROUP_HUES[1], 'frame', 'light')}`)
  })

  it('leaves a node outside every group to the theme, which draws it in the accent', () => {
    const { fillOf } = read(groupColours(twoGroups, 'light'))
    expect(fillOf('STORE')).toBeUndefined()
  })

  it('paints for the theme it is asked for', () => {
    const light = read(groupColours(twoGroups, 'light')).fillOf('FETCH')
    const dark = read(groupColours(twoGroups, 'dark')).fillOf('FETCH')
    expect(dark).toBe(paintHex(GROUP_HUES[0], 'fill', 'dark'))
    expect(dark).not.toBe(light)
  })

  it('colours a nested group in the hue of the group it sits in, on a panel a step stronger', () => {
    const model: FlowModel = {
      groups: [
        { id: 'INNER', nodes: ['A'] },
        { id: 'OUTER', nodes: ['B', 'INNER'] },
        { id: 'OTHER', nodes: ['C'] },
      ],
      nodes: ['A', 'B', 'C', 'INNER'].map((id) => ({ id })),
    }
    const { fillOf, panels, members } = read(groupColours(model, 'light', at(['OUTER', 'INNER', 'OTHER'])))
    expect(fillOf('A')).toBe(fillOf('B'))
    expect(fillOf('C')).not.toBe(fillOf('A'))
    expect(panels.get('INNER')).not.toBe(panels.get('OUTER'))
    // mermaid lists a nested group among its parent's nodes; a group id is never classed as a node.
    for (const list of members.values()) expect(list).not.toContain('INNER')
  })

  it('treats one group wrapping all the others as a frame: it stays neutral, and colour starts inside it', () => {
    const model: FlowModel = {
      groups: [
        { id: 'LEFT', nodes: ['A'] },
        { id: 'RIGHT', nodes: ['B'] },
        { id: 'SYSTEM', nodes: ['LEFT', 'RIGHT', 'C'] },
      ],
      nodes: ['A', 'B', 'C', 'LEFT', 'RIGHT'].map((id) => ({ id })),
    }
    const { fillOf, panels } = read(groupColours(model, 'light', at(['SYSTEM', 'LEFT', 'RIGHT'])))
    expect(panels.has('SYSTEM')).toBe(false)
    expect(fillOf('A')).toBe(paintHex(GROUP_HUES[0], 'fill', 'light'))
    expect(fillOf('B')).toBe(paintHex(GROUP_HUES[1], 'fill', 'light'))
    expect(fillOf('C')).toBeUndefined()
  })

  it('keeps colouring when there are more groups than hues', () => {
    const count = GROUP_HUES.length + 2
    const model: FlowModel = {
      groups: Array.from({ length: count }, (_, i) => ({ id: `G${i}`, nodes: [`N${i}`] })),
      nodes: Array.from({ length: count }, (_, i) => ({ id: `N${i}` })),
    }
    const { fillOf } = read(groupColours(model, 'light'))
    for (let i = 0; i < count; i++) expect(fillOf(`N${i}`), `N${i}`).toBe(paintHex(GROUP_HUES[i % GROUP_HUES.length], 'fill', 'light'))
  })

  it('without groups, colours what a node is — a decision, a store — and nothing else', () => {
    const model: FlowModel = {
      groups: [],
      nodes: [
        { id: 'START' },
        { id: 'ASK', shape: 'diamond' },
        { id: 'DB', shape: 'cylinder' },
        { id: 'STEP', shape: 'square' },
      ],
    }
    const { fillOf } = read(groupColours(model, 'light'))
    expect(fillOf('ASK')).toBe(paintHex(DECISION_HUE, 'fill', 'light'))
    expect(fillOf('DB')).toBe(paintHex(STORE_HUE, 'fill', 'light'))
    expect(fillOf('START')).toBeUndefined()
    expect(fillOf('STEP')).toBeUndefined()
  })

  it('adds nothing to a chart with neither groups nor decisions nor stores', () => {
    expect(groupColours({ groups: [], nodes: [{ id: 'A' }, { id: 'B', shape: 'round' }] }, 'dark')).toEqual([])
  })
})

describe('subgraphPositions', () => {
  it('finds each group where the text opens it, and puts groups it cannot find last', () => {
    const position = subgraphPositions('flowchart TB\n  subgraph B["Second"]\n  end\n  subgraph A [First]\n  end')
    expect(position('B')).toBeLessThan(position('A'))
    expect(position('subGraph7')).toBe(Number.MAX_SAFE_INTEGER)
  })

  it('does not mistake a group whose id starts another for it', () => {
    const position = subgraphPositions('flowchart TB\n  subgraph GW2\n  end\n  subgraph GW\n  end')
    expect(position('GW')).toBeGreaterThan(position('GW2'))
  })
})

describe('flowModelOf', () => {
  const parsed = (type: string, db: object) => ({ type, db })

  it('reads the groups and the nodes, with their shapes, of a parsed flowchart', () => {
    const model = flowModelOf(
      parsed('flowchart-v2', {
        getSubGraphs: () => [{ id: 'G', nodes: ['A'], title: 'Group' }],
        getVertices: () =>
          new Map([
            ['A', { id: 'A', type: 'diamond' }],
            ['B', { id: 'B', type: 'square' }],
          ]),
      }),
    )
    expect(model).toEqual({ groups: [{ id: 'G', nodes: ['A'] }], nodes: [{ id: 'A', shape: 'diamond' }, { id: 'B', shape: 'square' }] })
  })

  it('answers null for any other kind of diagram', () => {
    expect(flowModelOf(parsed('sequence', {}))).toBeNull()
  })

  it("answers null, rather than guessing, when mermaid's parse result no longer has this shape", () => {
    expect(flowModelOf(parsed('flowchart-v2', { getVertices: () => new Map() }))).toBeNull()
    expect(flowModelOf(parsed('flowchart-v2', { getSubGraphs: () => 'nope', getVertices: () => new Map() }))).toBeNull()
    expect(flowModelOf(null)).toBeNull()
  })
})
