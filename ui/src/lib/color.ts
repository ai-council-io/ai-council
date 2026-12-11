/**
 * Colour arithmetic in OKLCH, the space the app's design tokens are written in (`index.css`).
 *
 * One implementation for everything that reasons about colour: the token contrast gate
 * (`ui/tests/theme-contrast.test.ts`) and the diagram theme, which has to hand mermaid hex
 * values because mermaid's colour library reads nothing else.
 *
 * What it does not do: CSS named colours (`red`, `lightblue`) and `color-mix()` are not
 * parsed — `parseCssColor` answers `null` for them rather than guessing. Conversion to sRGB
 * CLIPS a colour sRGB cannot show, as browsers do with the app's own tokens; a colour whose hue
 * has to survive — the tints diagrams are drawn in — goes through `fitToSrgb` first, which lowers
 * its chroma instead (clipping turned a pale blue teal, 15° off).
 *
 * DOM-free on purpose: the node-side tests import it.
 */

export interface Oklch {
  /** Lightness, 0..1. */
  l: number
  /** Chroma, 0 for a grey. */
  c: number
  /** Hue in degrees. */
  h: number
}

export type Rgb = [number, number, number]

const OKLCH = /^\s*oklch\(\s*([\d.]+)(%?)\s+([\d.]+)\s+([\d.]+)\s*(?:\/\s*[\d.]+%?\s*)?\)\s*$/i

/** `oklch(0.145 0 0)` or `oklch(14.5% 0 0)`; `null` for anything else. */
export function parseOklch(text: string): Oklch | null {
  const m = OKLCH.exec(text)
  if (!m) return null
  const l = Number(m[1]) / (m[2] === '%' ? 100 : 1)
  return { l, c: Number(m[3]), h: Number(m[4]) }
}

function oklchToLinearSrgb({ l, c, h }: Oklch): Rgb {
  const hr = (h * Math.PI) / 180
  const a = c * Math.cos(hr)
  const b = c * Math.sin(hr)
  const l_ = (l + 0.3963377774 * a + 0.2158037573 * b) ** 3
  const m_ = (l - 0.1055613458 * a - 0.0638541728 * b) ** 3
  const s_ = (l - 0.0894841775 * a - 1.291485548 * b) ** 3
  return [
    4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_,
    -1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_,
    -0.0041960863 * l_ - 0.7034186147 * m_ + 1.707614701 * s_,
  ]
}

const toGamma = (v: number) => (v <= 0.0031308 ? 12.92 * v : 1.055 * v ** (1 / 2.4) - 0.055)
const toLinear = (v: number) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)
const clip = (v: number) => Math.min(1, Math.max(0, v))

/** Whether sRGB can show the colour: every linear channel within 0..1, a hair of slack for rounding. */
function inSrgb(color: Oklch): boolean {
  return oklchToLinearSrgb(color).every((v) => v >= -1e-4 && v <= 1 + 1e-4)
}

/**
 * The colour sRGB can show that keeps what matters in a tint: the same lightness and hue, with
 * as much of the chroma as fits — the way CSS Color 4 maps into a gamut.
 */
export function fitToSrgb(color: Oklch): Oklch {
  if (inSrgb(color)) return color
  let inside = 0
  let outside = color.c
  for (let i = 0; i < 24; i++) {
    const chroma = (inside + outside) / 2
    if (inSrgb({ ...color, c: chroma })) inside = chroma
    else outside = chroma
  }
  return { ...color, c: inside }
}

export function oklchToRgb(color: Oklch): Rgb {
  const [r, g, b] = oklchToLinearSrgb(color).map((v) => Math.round(clip(toGamma(v)) * 255))
  return [r, g, b]
}

export function toHex([r, g, b]: Rgb): string {
  return '#' + [r, g, b].map((v) => v.toString(16).padStart(2, '0')).join('')
}

export function oklchToHex(color: Oklch): string {
  return toHex(oklchToRgb(color))
}

export function rgbToOklch([r, g, b]: Rgb): Oklch {
  const [lr, lg, lb] = [r, g, b].map((v) => toLinear(v / 255))
  const l_ = Math.cbrt(0.4122214708 * lr + 0.5363325363 * lg + 0.0514459929 * lb)
  const m_ = Math.cbrt(0.2119034982 * lr + 0.6806995451 * lg + 0.1073969566 * lb)
  const s_ = Math.cbrt(0.0883024619 * lr + 0.2817188376 * lg + 0.6299787005 * lb)
  const l = 0.2104542553 * l_ + 0.793617785 * m_ - 0.0040720468 * s_
  const a = 1.9779984951 * l_ - 2.428592205 * m_ + 0.4505937099 * s_
  const bb = 0.0259040371 * l_ + 0.7827717662 * m_ - 0.808675766 * s_
  const c = Math.hypot(a, bb)
  const h = ((Math.atan2(bb, a) * 180) / Math.PI + 360) % 360
  return { l, c, h }
}

const HEX = /^\s*#([0-9a-f]{3}|[0-9a-f]{4}|[0-9a-f]{6}|[0-9a-f]{8})\s*$/i
const RGB = /^\s*rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*(?:,\s*[\d.]+%?\s*)?\)\s*$/i

/** Hex (3/4/6/8 digits), `rgb()`/`rgba()` or `oklch()`; alpha is dropped; `null` otherwise. */
export function parseCssColor(text: string): Rgb | null {
  const hex = HEX.exec(text)
  if (hex) {
    let digits = hex[1]
    if (digits.length <= 4) digits = [...digits].map((d) => d + d).join('')
    return [0, 2, 4].map((i) => parseInt(digits.slice(i, i + 2), 16)) as Rgb
  }
  const rgb = RGB.exec(text)
  if (rgb) return [rgb[1], rgb[2], rgb[3]].map((v) => Math.min(255, Number(v))) as Rgb
  const oklch = parseOklch(text)
  return oklch ? oklchToRgb(oklch) : null
}

/** WCAG relative luminance of an OKLCH colour, after clipping to sRGB. */
function luminance(color: Oklch): number {
  const [r, g, b] = oklchToLinearSrgb(color).map(clip)
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

/** WCAG contrast ratio, 1..21, order-independent. */
export function contrastRatio(a: Oklch, b: Oklch): number {
  const la = luminance(a)
  const lb = luminance(b)
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05)
}

/** The same colour, lighter (positive `delta`) or darker, lightness kept within 0..1. */
export function shiftLightness(color: Oklch, delta: number): Oklch {
  return { ...color, l: clip(color.l + delta) }
}

/** `t` of the way from `a` to `b`, interpolated in OKLab so a grey stays a grey. */
export function mixOklch(a: Oklch, b: Oklch, t: number): Oklch {
  const lab = ({ l, c, h }: Oklch) => [l, c * Math.cos((h * Math.PI) / 180), c * Math.sin((h * Math.PI) / 180)]
  const [la, aa, ba] = lab(a)
  const [lb, ab, bb] = lab(b)
  const l = la + (lb - la) * t
  const x = aa + (ab - aa) * t
  const y = ba + (bb - ba) * t
  return { l, c: Math.hypot(x, y), h: ((Math.atan2(y, x) * 180) / Math.PI + 360) % 360 }
}
