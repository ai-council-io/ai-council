/**
 * The diagram theme is judged on the tokens `index.css` actually ships — the same values a
 * browser reads when it draws a diagram — so a token edit that makes diagrams unreadable fails
 * here, not in someone's screenshot. Lives in `ui/tests/` for the reason `css-tokens.ts` gives.
 */
import { describe, expect, it } from 'vitest'
import { contrastRatio, parseCssColor, rgbToOklch, type Oklch, type Rgb } from '../src/lib/color'
import { DIAGRAM_TOKEN_NAMES, diagramTheme, type DiagramTokens, type DiagramTone } from '../src/lib/diagram/theme'
import { accentHue } from '../src/lib/diagram/palette'
import { themeBlocks } from './css-tokens'

const blocks = themeBlocks()

function tokensFor(tone: DiagramTone): DiagramTokens {
  const source = tone === 'light' ? blocks.light : blocks.dark
  const out = {} as DiagramTokens
  for (const name of DIAGRAM_TOKEN_NAMES) {
    expect(source[name], `index.css has no --color-${name}`).toBeDefined()
    out[name] = source[name]
  }
  return out
}

const FONT = 'system-ui, sans-serif'
const oklchOf = (hex: unknown): Oklch => rgbToOklch(parseCssColor(String(hex)) as Rgb)

const hueDistance = (a: number, b: number) => {
  const d = Math.abs(a - b) % 360
  return d > 180 ? 360 - d : d
}

// Every theme is judged twice: for a diagram that brings colours of its own (nodes stay neutral,
// the author's palette carries the meaning) and for one that brings none (nodes take the accent).
describe.each([
  ['light', false],
  ['light', true],
  ['dark', false],
  ['dark', true],
] as const)('the %s diagram theme, colourful: %s', (tone, colourful) => {
  const { themeVariables: v, themeCSS } = diagramTheme(tokensFor(tone), tone, FONT, { colourful })

  it('hands mermaid hex colours only, because its colour library reads nothing else', () => {
    const colours = Object.entries(v).filter(([, value]) => typeof value === 'string' && value.startsWith('#'))
    expect(colours.length).toBeGreaterThan(40)
    for (const [key, value] of colours) expect(value, key).toMatch(/^#[0-9a-f]{6}$/)
    for (const key of ['background', 'primaryColor', 'primaryTextColor', 'lineColor', 'clusterBkg', 'noteBkgColor', 'actorBkg', 'edgeLabelBackground']) {
      expect(v[key], key).toMatch(/^#[0-9a-f]{6}$/)
    }
  })

  it.each([
    ['primaryTextColor', 'primaryColor'],
    ['nodeTextColor', 'mainBkg'],
    ['textColor', 'clusterBkg'],
    ['textColor', 'background'],
    ['noteTextColor', 'noteBkgColor'],
    ['actorTextColor', 'actorBkg'],
    ['signalTextColor', 'background'],
    ['labelTextColor', 'labelBoxBkgColor'],
    ['loopTextColor', 'background'],
    // The numbers autonumber draws are text on a disc filled with the signal colour.
    ['sequenceNumberColor', 'signalColor'],
    ['stateLabelColor', 'stateBkg'],
    ['requirementTextColor', 'requirementBackground'],
  ])('keeps %s legible on %s (4.5:1)', (text, surface) => {
    expect(contrastRatio(oklchOf(v[text]), oklchOf(v[surface]))).toBeGreaterThanOrEqual(4.5)
  })

  it('draws lines a reader can see against the canvas (3:1, WCAG non-text)', () => {
    expect(contrastRatio(oklchOf(v.lineColor), oklchOf(v.background))).toBeGreaterThanOrEqual(3)
  })

  it('gives multi-series diagrams twelve distinct colours with legible labels on each', () => {
    const slices = Array.from({ length: 12 }, (_, i) => oklchOf(v[`pie${i + 1}`]))
    const hues = slices.map((s) => Math.round(s.h))
    expect(new Set(hues).size).toBe(12)
    for (const slice of slices) {
      expect(slice.c).toBeGreaterThan(0.05)
      expect(contrastRatio(oklchOf(v.pieSectionTextColor), slice)).toBeGreaterThanOrEqual(4.5)
    }
    for (let i = 0; i < 12; i++) {
      expect(contrastRatio(oklchOf(v[`cScaleLabel${i}`]), oklchOf(v[`cScale${i}`])), `cScale${i}`).toBeGreaterThanOrEqual(4.5)
    }
  })

  it('draws in the app font', () => {
    expect(v.fontFamily).toBe(FONT)
  })

  it(colourful
    ? "draws nodes, participants, states and classes in the app's accent"
    : 'keeps nodes neutral, so the colours the author chose are the ones that stand out', () => {
    const accent = accentHue(tokensFor(tone).ring)
    for (const key of ['primaryColor', 'mainBkg', 'actorBkg', 'stateBkg', 'nodeBorder', 'actorBorder']) {
      const colour = oklchOf(v[key])
      if (colourful) {
        expect(colour.c, key).toBeGreaterThan(0.02)
        expect(hueDistance(colour.h, accent), key).toBeLessThan(5)
      } else {
        expect(colour.c, key).toBeLessThan(0.02)
      }
    }
  })

  it("leaves a group's title to the colour its group gives it", () => {
    // mermaid puts a group's own colour on the label's span (inline, !important). A rule that
    // coloured the paragraph inside it directly would win over that and paint every title grey.
    expect(themeCSS).toMatch(/\.cluster-label \.nodeLabel \{ color: #[0-9a-f]{6}; \}/)
    expect(themeCSS).not.toMatch(/\.cluster-label (?:p|span)[^{]*\{[^}]*\bcolor:/)
  })

  it('shades with a shadow drawn for its own canvas', () => {
    expect(String(v.dropShadow)).toMatch(/^drop-shadow\(/)
    expect(themeCSS).toContain('rx: 6px')
  })
})

describe('the diagram theme follows the tokens', () => {
  it('moves the canvas when the background token moves', () => {
    const tokens = tokensFor('light')
    const warm = { ...tokens, background: { l: 0.97, c: 0.01, h: 80 } }
    expect(diagramTheme(warm, 'light', FONT).themeVariables.background).not.toBe(
      diagramTheme(tokens, 'light', FONT).themeVariables.background,
    )
  })

  it('draws the two themes differently', () => {
    const light = diagramTheme(tokensFor('light'), 'light', FONT).themeVariables
    const dark = diagramTheme(tokensFor('dark'), 'dark', FONT).themeVariables
    expect(light.background).not.toBe(dark.background)
    expect(light.dropShadow).not.toBe(dark.dropShadow)
    expect(light.darkMode).toBe(false)
    expect(dark.darkMode).toBe(true)
  })
})
