/**
 * What the page says about how a diagram should look: the colour tokens `index.css` defines,
 * the font the app is set in, and what a CSS colour name means. The DOM-side half of the
 * diagram theme — `theme.ts` stays pure and is tested on the shipped tokens instead.
 */
import { parseCssColor, parseOklch, type Rgb } from '@/lib/color'
import { DIAGRAM_TOKEN_NAMES, type DiagramTokens, type DiagramTone } from './theme'

/** The values `index.css` shipped with when this was written, used only for a token the page lacks. */
const FALLBACK: Record<DiagramTone, DiagramTokens> = {
  light: {
    background: { l: 1, c: 0, h: 0 },
    foreground: { l: 0.145, c: 0, h: 0 },
    card: { l: 1, c: 0, h: 0 },
    'muted-foreground': { l: 0.556, c: 0, h: 0 },
    border: { l: 0.922, c: 0, h: 0 },
    ring: { l: 0.708, c: 0.165, h: 254.624 },
  },
  dark: {
    background: { l: 0.145, c: 0, h: 0 },
    foreground: { l: 0.985, c: 0, h: 0 },
    card: { l: 0.145, c: 0, h: 0 },
    'muted-foreground': { l: 0.708, c: 0, h: 0 },
    border: { l: 0.269, c: 0, h: 0 },
    ring: { l: 0.551, c: 0.027, h: 264.364 },
  },
}

const reported = new Set<string>()

/**
 * The diagram tokens as the page currently resolves them — the `.dark` class included, so the
 * answer follows a theme switch. A token that is missing or not written as `oklch()` falls back
 * to its shipped value, and says so once in the console: a diagram in the right colours is worth
 * more than a diagram that refuses to draw, but the fallback must not be silent.
 */
export function readDiagramTokens(tone: DiagramTone): DiagramTokens {
  const style = getComputedStyle(document.documentElement)
  const tokens = {} as DiagramTokens
  for (const name of DIAGRAM_TOKEN_NAMES) {
    const raw = style.getPropertyValue(`--color-${name}`)
    const parsed = parseOklch(raw)
    if (parsed) {
      tokens[name] = parsed
      continue
    }
    if (!reported.has(name)) {
      reported.add(name)
      console.warn(
        `Diagram theme: --color-${name} reads ${JSON.stringify(raw.trim())}, not an oklch() value; ` +
          'drawing with the value index.css shipped with.',
      )
    }
    tokens[name] = FALLBACK[tone][name]
  }
  return tokens
}

/** The font the app is set in, so a diagram reads as part of the page around it. */
export function readAppFontFamily(): string {
  return getComputedStyle(document.body).fontFamily || 'system-ui, sans-serif'
}

let canvas: CanvasRenderingContext2D | null | undefined

/**
 * A CSS colour name (`lightblue`) as sRGB, answered by the browser itself so the list of names
 * is never ours to keep. `null` for anything that is not an opaque colour — `none`,
 * `transparent`, a typo — so such a value is left exactly as the author wrote it.
 */
export function resolveCssColorName(name: string): Rgb | null {
  if (canvas === undefined) canvas = document.createElement('canvas').getContext('2d')
  if (!canvas) return null
  const sentinel = '#010203'
  canvas.fillStyle = sentinel
  canvas.fillStyle = name
  const resolved = String(canvas.fillStyle)
  if (resolved === sentinel || /^rgba\(.*,\s*0\)$/.test(resolved)) return null
  return parseCssColor(resolved)
}
