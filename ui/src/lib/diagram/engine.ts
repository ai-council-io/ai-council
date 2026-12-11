/**
 * Draws a mermaid diagram in the house style (ADR-176): mermaid 12, the `neo` look, the ELK
 * layout, a theme made from the app's tokens, the display passes of `source.ts`, and — for a
 * diagram that brings no colours of its own — the accent and a hue per group (`groups.ts`).
 *
 * What it does NOT do, first:
 *  - It does not cache drawings. A theme switch or a remount draws again (0.1–0.6 s a diagram,
 *    measured on the knowledge base); the component keeps the old picture up meanwhile.
 *  - It draws one diagram at a time. mermaid keeps ONE global configuration, so two drawings in
 *    flight could take each other's theme; a page with several diagrams fills in one by one.
 *  - Its layout fallback is narrow: only a diagram that PARSES but that ELK cannot lay out is
 *    drawn again with dagre. A parse error is reported as one, never retried.
 *  - Colours of ours never cost a diagram: the statements are checked by a parse before drawing,
 *    and a diagram they would break is drawn without them (said in the console).
 *
 * mermaid is fetched with the first diagram, never with the page (ADR-122): its chunks are the
 * largest the app has, and most pages draw nothing. A failed fetch is not remembered, so a later
 * diagram tries again — though a browser can keep answering a failed module fetch from its own
 * module map until the page reloads, which is why the load error asks for a reload.
 */
import type { Mermaid, MermaidConfig } from 'mermaid'
import { flowModelOf, groupColours, subgraphPositions } from './groups'
import { carriesColour, prepareSource } from './source'
import { diagramTheme, type DiagramTone } from './theme'
import { readAppFontFamily, readDiagramTokens, resolveCssColorName } from './tokens'

/** `load`: the renderer never arrived. `parse`: the text is not valid mermaid. `render`: it parses and still cannot be drawn. */
export type DiagramErrorKind = 'load' | 'parse' | 'render'

export class DiagramError extends Error {
  readonly kind: DiagramErrorKind

  constructor(kind: DiagramErrorKind, message: string) {
    super(message)
    this.name = 'DiagramError'
    this.kind = kind
  }
}

export interface RenderedDiagram {
  svg: string
  /** The id mermaid gave the drawing; unique per drawing, and every id inside the SVG starts with it. */
  id: string
  /** Natural size, from the drawing's own viewBox. */
  width: number
  height: number
  layout: 'elk' | 'dagre'
}

/**
 * Configuration a diagram's own `%%{init}%%` or front matter may not change. `secure` REPLACES
 * mermaid's default list, so that list is restated first: dropping it would let a diagram lower
 * its own security level.
 */
const SECURE_KEYS = [
  'secure', 'securityLevel', 'startOnLoad', 'maxTextSize', 'suppressErrorRendering', 'maxEdges',
  'theme', 'themeVariables', 'themeCSS', 'look', 'fontFamily', 'darkMode',
]

let mermaidReady: Promise<Mermaid> | null = null

function loadMermaid(): Promise<Mermaid> {
  mermaidReady ??= import('mermaid').then(
    ({ default: mermaid }) => mermaid,
    (err: unknown) => {
      mermaidReady = null
      throw err
    },
  )
  return mermaidReady
}

/** The error's own words, and its cause's when it wraps one — the cause is usually the useful half. */
function messageOf(err: unknown): string {
  if (!(err instanceof Error)) return String(err)
  return err.cause instanceof Error ? `${err.message} (${err.cause.message})` : err.message
}

let drawings = 0
let queue: Promise<unknown> = Promise.resolve()

function measure(svg: string, id: string, layout: RenderedDiagram['layout']): RenderedDiagram {
  const box = /viewBox="[-\d.]+\s+[-\d.]+\s+([\d.]+)\s+([\d.]+)"/.exec(svg)
  return { svg, id, layout, width: box ? Number(box[1]) : 0, height: box ? Number(box[2]) : 0 }
}

async function draw(source: string, tone: DiagramTone): Promise<RenderedDiagram> {
  let mermaid: Mermaid
  try {
    mermaid = await loadMermaid()
  } catch (err) {
    throw new DiagramError('load', messageOf(err))
  }

  const colourful = !carriesColour(source)
  const { themeVariables, themeCSS } = diagramTheme(readDiagramTokens(tone), tone, readAppFontFamily(), { colourful })
  const prepared = prepareSource(source, tone, resolveCssColorName)
  const configure = (layout: RenderedDiagram['layout']) =>
    mermaid.initialize({
      startOnLoad: false,
      securityLevel: 'strict',
      secure: SECURE_KEYS,
      suppressErrorRendering: true,
      theme: 'base',
      look: 'neo',
      layout,
      themeVariables,
      themeCSS,
      fontFamily: String(themeVariables.fontFamily),
      flowchart: { wrappingWidth: 240 },
    } as MermaidConfig)

  configure('elk')
  const text = colourful ? await withGroupColours(mermaid, prepared, tone) : prepared
  const id = `mmd-render-${++drawings}`
  try {
    return measure((await mermaid.render(id, text)).svg, id, 'elk')
  } catch (elkError) {
    try {
      await mermaid.parse(text)
    } catch (parseError) {
      throw new DiagramError('parse', messageOf(parseError))
    }
    console.warn(`ELK could not lay out a diagram that parses (${messageOf(elkError)}); drawing it with dagre instead`)
    configure('dagre')
    const retryId = `mmd-render-${++drawings}`
    try {
      return measure((await mermaid.render(retryId, text)).svg, retryId, 'dagre')
    } catch (dagreError) {
      throw new DiagramError('render', messageOf(dagreError))
    }
  }
}

/**
 * The text with its groups coloured (`groups.ts`), or the text as it was: when it is not a
 * flowchart, has nothing to colour, or does not parse — that error is the render's to report, so
 * it reads exactly as it always did. Statements that would make a parsing text fail are dropped.
 */
async function withGroupColours(mermaid: Mermaid, text: string, tone: DiagramTone): Promise<string> {
  let lines: string[]
  try {
    const model = flowModelOf(await mermaid.mermaidAPI.getDiagramFromText(text))
    lines = model ? groupColours(model, tone, subgraphPositions(text)) : []
  } catch {
    return text
  }
  if (lines.length === 0) return text
  const painted = `${text}\n${lines.join('\n')}`
  try {
    await mermaid.parse(painted)
    return painted
  } catch (err) {
    console.warn(`Colouring a diagram's groups would stop it parsing (${messageOf(err)}); drawing it without them`)
    return text
  }
}

/** Draw `source` for the given theme. Drawings run one at a time, in the order asked for. */
export function renderDiagram(source: string, tone: DiagramTone): Promise<RenderedDiagram> {
  const drawing = queue.then(() => draw(source, tone))
  queue = drawing.catch(() => undefined)
  return drawing
}

/** The smallest drawing that walks the same road a knowledge diagram does: a flowchart, laid out by ELK. */
const WARM_UP = 'flowchart TD\n  a --> b'

let warmedUp: Promise<void> | null = null

/**
 * Fetch the engine before a person opens the first diagram (ADR-203).
 *
 * mermaid, the flowchart grammar and the ELK layout are lazy chunks fetched on the first drawing,
 * so the first diagram a person opened stood as an empty block for ~0.6 s on keycloak
 * (2026-10-12). A page that lists diagrams calls this when the browser is idle; drawing a
 * two-node flowchart through the same queue pulls every chunk a real diagram needs. Once per page
 * load, and a failure is not reported here — the diagram that needs the engine reports its own.
 */
export function preloadDiagramEngine(tone: DiagramTone): Promise<void> {
  warmedUp ??= renderDiagram(WARM_UP, tone).then(
    () => undefined,
    () => {
      warmedUp = null
    },
  )
  return warmedUp
}

/**
 * The same drawing with ids of its own, for showing a second copy on the page (full screen).
 * Arrowheads are markers referenced by id; with two copies sharing ids, both would point into
 * whichever copy the document found first.
 */
export function forFullScreen(svg: string, id: string): string {
  return svg.split(id).join(`${id}-full`)
}
