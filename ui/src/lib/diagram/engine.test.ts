import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { accentHue, paintHex } from './palette'

// mermaid is loaded with the first diagram and cached at module level, so every test gets a
// fresh copy of the engine — and its own stand-in for mermaid and for the page's tokens.
interface InitConfig {
  layout?: string
  secure?: string[]
  themeVariables: Record<string, unknown>
}

const log: string[] = []
const fakeMermaid = {
  initialize: vi.fn((config: InitConfig) => log.push(`initialize:${config.layout}`)),
  render: vi.fn(),
  parse: vi.fn(),
  mermaidAPI: { getDiagramFromText: vi.fn() },
}

/** What mermaid's parse of a flowchart looks like to the colouring: groups and nodes. */
const parsedFlowchart = (groups: { id: string; nodes: string[] }[], nodes: string[]) => ({
  type: 'flowchart-v2',
  db: { getSubGraphs: () => groups, getVertices: () => new Map(nodes.map((id) => [id, { id }])) },
})

const TOKENS = {
  background: { l: 1, c: 0, h: 0 },
  foreground: { l: 0.145, c: 0, h: 0 },
  card: { l: 1, c: 0, h: 0 },
  'muted-foreground': { l: 0.556, c: 0, h: 0 },
  border: { l: 0.922, c: 0, h: 0 },
  ring: { l: 0.708, c: 0.165, h: 254.624 },
}

async function freshEngine() {
  vi.resetModules()
  return import('./engine')
}

const svgOf = (id: string, w = 320, h = 180) =>
  `<svg id="${id}" width="100%" style="max-width: ${w}px;" viewBox="0 0 ${w} ${h}"><g></g></svg>`

beforeEach(() => {
  log.length = 0
  fakeMermaid.initialize.mockClear()
  fakeMermaid.render.mockReset()
  fakeMermaid.parse.mockReset()
  fakeMermaid.render.mockImplementation(async (id: string) => {
    log.push(`render:${id}`)
    return { svg: svgOf(id) }
  })
  fakeMermaid.parse.mockResolvedValue({ diagramType: 'flowchart-v2' })
  fakeMermaid.mermaidAPI.getDiagramFromText.mockReset()
  fakeMermaid.mermaidAPI.getDiagramFromText.mockResolvedValue(parsedFlowchart([], []))
  vi.doMock('mermaid', () => ({ default: fakeMermaid }))
  vi.doMock('./tokens', () => ({
    readDiagramTokens: () => TOKENS,
    readAppFontFamily: () => 'system-ui, sans-serif',
    resolveCssColorName: () => null,
  }))
})

afterEach(() => {
  vi.doUnmock('mermaid')
  vi.doUnmock('./tokens')
  vi.restoreAllMocks()
})

describe('renderDiagram', () => {
  it('draws in the house style: strict, base theme, neo look, ELK layout, theme keys locked', async () => {
    const { renderDiagram } = await freshEngine()
    await renderDiagram('flowchart LR\n  A --> B', 'light')

    const config = fakeMermaid.initialize.mock.calls[0][0]
    expect(config).toMatchObject({
      startOnLoad: false,
      securityLevel: 'strict',
      suppressErrorRendering: true,
      theme: 'base',
      look: 'neo',
      layout: 'elk',
    })
    // A diagram's own %%{init}%% may not recolour it, and mermaid's own locks stay locked:
    // `secure` REPLACES mermaid's default list rather than extending it.
    expect(config.secure).toEqual(
      expect.arrayContaining([
        'secure', 'securityLevel', 'startOnLoad', 'maxTextSize', 'suppressErrorRendering', 'maxEdges',
        'theme', 'themeVariables', 'themeCSS', 'look', 'fontFamily', 'darkMode',
      ]),
    )
    expect(config.themeVariables.darkMode).toBe(false)
    expect(config.themeVariables.fontFamily).toBe('system-ui, sans-serif')
  })

  it('hands mermaid the prepared text, not the stored one', async () => {
    const { renderDiagram } = await freshEngine()
    await renderDiagram('flowchart LR\n  A["claude --resume <id>"]', 'dark')
    expect(fakeMermaid.render.mock.calls[0][1]).toBe('flowchart LR\n  A["claude --resume #lt;id#gt;"]')
    expect(fakeMermaid.initialize.mock.calls[0][0].themeVariables.darkMode).toBe(true)
  })

  it('reports the natural size and a fresh id for every drawing', async () => {
    const { renderDiagram } = await freshEngine()
    const first = await renderDiagram('flowchart LR\n  A', 'light')
    const second = await renderDiagram('flowchart LR\n  A', 'light')
    expect(first).toMatchObject({ width: 320, height: 180, layout: 'elk' })
    expect(first.svg).toContain(`id="${first.id}"`)
    expect(second.id).not.toBe(first.id)
  })

  it('draws one diagram at a time, because mermaid keeps one global configuration', async () => {
    let release!: () => void
    fakeMermaid.render.mockImplementationOnce(async (id: string) => {
      log.push(`render-start:${id}`)
      await new Promise<void>((resolve) => (release = resolve))
      log.push(`render-end:${id}`)
      return { svg: svgOf(id) }
    })
    const { renderDiagram } = await freshEngine()

    const first = renderDiagram('flowchart LR\n  A', 'light')
    const second = renderDiagram('flowchart LR\n  B', 'dark')
    await vi.waitFor(() => expect(log).toContain('render-start:mmd-render-1'))
    expect(log.filter((line) => line.startsWith('initialize'))).toHaveLength(1)

    release()
    await Promise.all([first, second])
    expect(log).toEqual(['initialize:elk', 'render-start:mmd-render-1', 'render-end:mmd-render-1', 'initialize:elk', 'render:mmd-render-2'])
  })

  it('lays out with dagre when ELK fails on a diagram that parses, and says so', async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    fakeMermaid.render.mockRejectedValueOnce(new Error('ELK: edge to a missing port'))
    const { renderDiagram } = await freshEngine()

    const drawn = await renderDiagram('flowchart LR\n  A --> B', 'light')

    expect(drawn.layout).toBe('dagre')
    expect(fakeMermaid.initialize.mock.calls.map((call) => call[0].layout)).toEqual(['elk', 'dagre'])
    expect(warn).toHaveBeenCalledWith(expect.stringContaining('ELK: edge to a missing port'))
  })

  it('names a text mermaid cannot parse as a parse error, and does not retry it', async () => {
    fakeMermaid.render.mockRejectedValue(new Error('Parse error on line 2: unexpected token'))
    fakeMermaid.parse.mockRejectedValue(new Error('Parse error on line 2: unexpected token'))
    const { renderDiagram, DiagramError } = await freshEngine()

    const failure = await renderDiagram('flowchart LR\n  A --', 'light').catch((err: unknown) => err)

    expect(failure).toBeInstanceOf(DiagramError)
    expect(failure).toMatchObject({ kind: 'parse', message: 'Parse error on line 2: unexpected token' })
    expect(fakeMermaid.render).toHaveBeenCalledTimes(1)
  })

  it('names a diagram that parses but cannot be drawn at all as a render error', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    fakeMermaid.render.mockRejectedValue(new Error('Cannot read properties of undefined'))
    const { renderDiagram } = await freshEngine()

    await expect(renderDiagram('flowchart LR\n  A', 'light')).rejects.toMatchObject({ kind: 'render' })
    expect(fakeMermaid.render).toHaveBeenCalledTimes(2)
  })

  it('tells a renderer that never arrived apart from a broken diagram, and tries again later', async () => {
    vi.doMock('mermaid', () => {
      throw new Error('Failed to fetch dynamically imported module: /assets/mermaid.core.js')
    })
    const { renderDiagram } = await freshEngine()
    const failure = await renderDiagram('flowchart LR\n  A', 'light').catch((err: unknown) => err)
    expect(failure).toMatchObject({ kind: 'load' })
    expect(String((failure as Error).message)).toContain('Failed to fetch dynamically imported module')

    vi.doMock('mermaid', () => ({ default: fakeMermaid }))
    await expect(renderDiagram('flowchart LR\n  A', 'light')).resolves.toMatchObject({ layout: 'elk' })
  })

  it('keeps the queue alive after a failure', async () => {
    fakeMermaid.render.mockRejectedValueOnce(new Error('Parse error'))
    fakeMermaid.parse.mockRejectedValueOnce(new Error('Parse error'))
    const { renderDiagram } = await freshEngine()
    await expect(renderDiagram('bad', 'light')).rejects.toMatchObject({ kind: 'parse' })
    await expect(renderDiagram('flowchart LR\n  A', 'light')).resolves.toMatchObject({ layout: 'elk' })
  })
})

describe('colours of our own, for a diagram that brings none', () => {
  const grouped = 'flowchart LR\n  subgraph G1\n    A\n  end\n  subgraph G2\n    B\n  end\n  A --> B'
  const accentFill = paintHex(accentHue(TOKENS.ring), 'fill', 'light')

  it('draws its nodes in the accent and each group in a hue, checking the text still parses first', async () => {
    fakeMermaid.mermaidAPI.getDiagramFromText.mockResolvedValue(
      parsedFlowchart([{ id: 'G1', nodes: ['A'] }, { id: 'G2', nodes: ['B'] }], ['A', 'B']),
    )
    const { renderDiagram } = await freshEngine()

    await renderDiagram(grouped, 'light')

    const drawn: string = fakeMermaid.render.mock.calls[0][1]
    expect(drawn.startsWith(`${grouped}\n`)).toBe(true)
    expect(drawn).toMatch(/\nclassDef aicGroup0 fill:#[0-9a-f]{6}/)
    expect(drawn).toContain('\nclass A aicGroup0')
    expect(drawn).toContain('\nclass B aicGroup1')
    expect(fakeMermaid.parse).toHaveBeenCalledWith(drawn)
    expect(fakeMermaid.initialize.mock.calls[0][0].themeVariables.mainBkg).toBe(accentFill)
  })

  it("leaves an author's colours alone: none of ours are added, and nodes stay neutral", async () => {
    const { renderDiagram } = await freshEngine()

    await renderDiagram(`${grouped}\n  classDef hot fill:#ff0000\n  class A hot`, 'light')

    expect(fakeMermaid.mermaidAPI.getDiagramFromText).not.toHaveBeenCalled()
    expect(fakeMermaid.render.mock.calls[0][1]).not.toContain('aicGroup')
    expect(fakeMermaid.initialize.mock.calls[0][0].themeVariables.mainBkg).not.toBe(accentFill)
  })

  it('draws a text that does not parse as written, so its parse error reads as it always did', async () => {
    fakeMermaid.mermaidAPI.getDiagramFromText.mockRejectedValue(new Error('Parse error on line 2'))
    fakeMermaid.render.mockRejectedValue(new Error('Parse error on line 2'))
    fakeMermaid.parse.mockRejectedValue(new Error('Parse error on line 2'))
    const { renderDiagram } = await freshEngine()

    await expect(renderDiagram('flowchart LR\n  A --', 'light')).rejects.toMatchObject({ kind: 'parse' })
    expect(fakeMermaid.render.mock.calls[0][1]).toBe('flowchart LR\n  A --')
  })

  it('draws without its colours, and says why, a diagram they would have broken', async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    fakeMermaid.mermaidAPI.getDiagramFromText.mockResolvedValue(parsedFlowchart([{ id: 'G1', nodes: ['A'] }], ['A']))
    fakeMermaid.parse.mockRejectedValueOnce(new Error('Parse error: unexpected class'))
    const { renderDiagram } = await freshEngine()

    await renderDiagram(grouped, 'light')

    expect(fakeMermaid.render.mock.calls[0][1]).toBe(grouped)
    expect(warn).toHaveBeenCalledWith(expect.stringContaining('unexpected class'))
  })
})

describe('forFullScreen', () => {
  it('gives the copy its own ids, so its arrow markers do not point into the inline one', async () => {
    const { forFullScreen } = await freshEngine()
    const svg = '<svg id="mmd-render-3"><style>#mmd-render-3 .node{}</style><marker id="mmd-render-3_arrow"/><path marker-end="url(#mmd-render-3_arrow)"/></svg>'
    const copy = forFullScreen(svg, 'mmd-render-3')
    expect(copy).not.toMatch(/mmd-render-3(?!-full)/)
    expect(copy).toContain('id="mmd-render-3-full"')
    expect(copy).toContain('url(#mmd-render-3-full_arrow)')
  })
})
