/**
 * The app's design tokens, turned into a mermaid theme (ADR-176).
 *
 * Diagrams are drawn in the house style, not in a style of their own: the canvas, text, card,
 * border and muted tokens of `index.css` decide every neutral a diagram uses, so a change to
 * the tokens reaches diagrams without anyone touching this file. The legibility of the result
 * is pinned on the SHIPPED tokens by `ui/tests/diagram-theme.test.ts`.
 *
 * What it does not do: it does not read the DOM (the caller hands the tokens in — see
 * `tokens.ts`), and it does not colour what an author coloured (`source.ts` tones those). Hues of
 * its own come in two places only: the categorical palette of pie charts, mind maps, timelines and
 * git graphs, and — for a diagram that brings no colours of its own (`colourful`) — the app's
 * accent, the hue of its focus ring, on nodes, participants, states and classes. Groups of such a
 * diagram get their hues from `groups.ts`.
 */
import { mixOklch, oklchToHex, shiftLightness, type Oklch } from '@/lib/color'
import { accentHue, paintHex } from './palette'

/** Which of the app's two themes a diagram is drawn for. */
export type DiagramTone = 'light' | 'dark'

/** The `index.css` tokens a diagram is drawn from, named as there without `--color-`. */
export const DIAGRAM_TOKEN_NAMES = ['background', 'foreground', 'card', 'muted-foreground', 'border', 'ring'] as const
export type DiagramTokenName = (typeof DIAGRAM_TOKEN_NAMES)[number]
export type DiagramTokens = Record<DiagramTokenName, Oklch>

export interface DiagramTheme {
  themeVariables: Record<string, string | number | boolean>
  themeCSS: string
}

/** Tailwind v4 amber-500 — the colour the app's notices are tinted with (`Notice`, `MergeCheck`). */
const NOTICE_AMBER: Oklch = { l: 0.769, c: 0.188, h: 70.08 }

/**
 * Twelve hues for series, ordered so neighbours differ. Drawn at one lightness and chroma per
 * theme, so no series shouts louder than another and one dark label reads on all of them.
 */
const SERIES_HUES = [250, 150, 60, 25, 300, 195, 85, 350, 120, 275, 40, 220]

function roles(tokens: DiagramTokens, tone: DiagramTone) {
  const light = tone === 'light'
  const canvas = tokens.background
  // In dark mode the card IS the page colour, so a node lifts itself a step off it.
  const surface = light ? tokens.card : shiftLightness(tokens.card, 0.06)
  return {
    canvas,
    ink: tokens.foreground,
    inkMuted: tokens['muted-foreground'],
    surface,
    cluster: shiftLightness(canvas, light ? -0.015 : 0.03),
    // The token border is drawn for dividers on a flat page; a node beside a shadow needs a step more.
    border: shiftLightness(tokens.border, light ? -0.05 : 0.07),
    // Lines are muted text pulled a quarter of the way towards the canvas: quieter than words,
    // still 3:1 against the page (pinned by the tests).
    line: mixOklch(tokens['muted-foreground'], canvas, 0.25),
    noteFill: mixOklch(surface, NOTICE_AMBER, light ? 0.1 : 0.14),
    noteBorder: mixOklch(surface, NOTICE_AMBER, light ? 0.5 : 0.45),
    series: SERIES_HUES.map((h) => ({ l: light ? 0.74 : 0.66, c: 0.12, h })),
    seriesTint: SERIES_HUES.map((h) => ({ l: light ? 0.92 : 0.34, c: light ? 0.05 : 0.06, h })),
    // Labels drawn ON a series colour: dark on both themes, since the series are mid-tones.
    seriesInk: { l: 0.2, c: 0, h: 0 } as Oklch,
    shadow: light
      ? 'drop-shadow(0 1px 2px rgba(0, 0, 0, 0.08))'
      : 'drop-shadow(0 1px 2px rgba(0, 0, 0, 0.55))',
  }
}

export interface DiagramThemeOptions {
  /**
   * The diagram brings no colours of its own (`carriesColour` is false): draw its nodes in the
   * app's accent instead of neutral. Off, the neutral nodes leave the author's colours to carry
   * the meaning.
   */
  colourful?: boolean
}

export function diagramTheme(
  tokens: DiagramTokens,
  tone: DiagramTone,
  fontFamily: string,
  { colourful = false }: DiagramThemeOptions = {},
): DiagramTheme {
  const r = roles(tokens, tone)
  const hex = oklchToHex
  const [canvas, ink, inkMuted, surface, cluster, border, line] = [
    r.canvas, r.ink, r.inkMuted, r.surface, r.cluster, r.border, r.line,
  ].map(hex)

  const series: Record<string, string> = {}
  r.series.forEach((colour, i) => {
    series[`pie${i + 1}`] = hex(colour)
    if (i < 8) {
      series[`git${i}`] = hex(colour)
      series[`gitBranchLabel${i}`] = hex(r.seriesInk)
      series[`venn${i + 1}`] = hex(colour)
      series[`fillType${i}`] = hex(r.seriesTint[i])
    }
  })
  r.seriesTint.forEach((colour, i) => {
    series[`cScale${i}`] = hex(colour)
    series[`cScaleLabel${i}`] = ink
  })

  const themeVariables: DiagramTheme['themeVariables'] = {
    darkMode: tone === 'dark',
    background: canvas,
    fontFamily,
    fontSize: '14px',
    radius: 6,
    strokeWidth: 1,
    useGradient: false,
    dropShadow: r.shadow,

    primaryColor: surface,
    primaryTextColor: ink,
    primaryBorderColor: border,
    secondaryColor: cluster,
    secondaryTextColor: ink,
    secondaryBorderColor: border,
    tertiaryColor: cluster,
    tertiaryTextColor: ink,
    tertiaryBorderColor: border,
    mainBkg: surface,
    nodeBkg: surface,
    nodeBorder: border,
    border2: border,
    nodeTextColor: ink,
    textColor: ink,
    titleColor: ink,
    lineColor: line,
    defaultLinkColor: line,
    arrowheadColor: line,
    clusterBkg: cluster,
    clusterBorder: border,
    edgeLabelBackground: canvas,

    noteBkgColor: hex(r.noteFill),
    noteBorderColor: hex(r.noteBorder),
    noteTextColor: ink,

    actorBkg: surface,
    actorBorder: border,
    actorTextColor: ink,
    actorLineColor: border,
    // Arrows of a sequence diagram carry text and numbered discs, so they take the muted TEXT
    // colour rather than the quieter line colour of a flowchart.
    signalColor: inkMuted,
    signalTextColor: ink,
    labelBoxBkgColor: cluster,
    labelBoxBorderColor: border,
    labelTextColor: ink,
    loopTextColor: inkMuted,
    activationBkgColor: cluster,
    activationBorderColor: border,
    sequenceNumberColor: canvas,

    stateBkg: surface,
    stateLabelColor: ink,
    transitionColor: line,
    transitionLabelColor: inkMuted,
    compositeBackground: cluster,
    compositeTitleBackground: cluster,
    compositeBorder: border,
    altBackground: cluster,
    labelBackgroundColor: canvas,
    innerEndBackground: ink,
    specialStateColor: ink,

    classText: ink,
    attributeBackgroundColorOdd: surface,
    attributeBackgroundColorEven: cluster,
    rowOdd: surface,
    rowEven: cluster,
    relationColor: line,
    relationLabelBackground: canvas,
    relationLabelColor: inkMuted,
    requirementBackground: surface,
    requirementBorderColor: border,
    requirementTextColor: ink,

    pieTitleTextColor: ink,
    pieLegendTextColor: ink,
    pieSectionTextColor: hex(r.seriesInk),
    pieStrokeColor: canvas,
    pieOuterStrokeColor: border,
    ...series,
  }

  if (colourful) {
    const accent = accentHue(tokens.ring)
    const [fill, stroke, text] = (['fill', 'stroke', 'text'] as const).map((role) => paintHex(accent, role, tone))
    Object.assign(themeVariables, {
      primaryColor: fill,
      mainBkg: fill,
      nodeBkg: fill,
      primaryBorderColor: stroke,
      nodeBorder: stroke,
      primaryTextColor: text,
      nodeTextColor: text,
      actorBkg: fill,
      actorBorder: stroke,
      actorTextColor: text,
      activationBkgColor: fill,
      activationBorderColor: stroke,
      stateBkg: fill,
      stateLabelColor: text,
      classText: text,
    })
  }

  // Only what the variables cannot say. Corner radii follow the app: 6 px like its controls
  // (`rounded-md`), 12 px for a group like its cards (`rounded-xl`), 4 px for a label pill.
  // A group's title is coloured on its label span only: mermaid puts a group's own colour there
  // (inline, !important), and a rule on the paragraph inside would override it with grey.
  const themeCSS = `
    .node rect.label-container, .node rect.basic { rx: 6px; ry: 6px; }
    .cluster rect { rx: 12px; ry: 12px; }
    .cluster-label .nodeLabel, .cluster-label span, .cluster-label p { font-size: 12px; font-weight: 600; }
    .cluster-label .nodeLabel { color: ${inkMuted}; }
    .edgeLabel, .edgeLabel p, .edgeLabel span { font-size: 12px; color: ${inkMuted}; }
    .edgeLabel .labelBkg { background-color: ${canvas}; border-radius: 4px; padding: 0 3px; }
    .flowchart-link { stroke-width: 1.5px; }
    rect.actor { rx: 6px; ry: 6px; }
    .note { rx: 6px; ry: 6px; }
    .labelBox { rx: 4px; ry: 4px; }
    .messageText { font-size: 13px; }
    g rect.rect { filter: none; }
  `
  return { themeVariables, themeCSS }
}
