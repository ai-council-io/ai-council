import { describe, expect, it } from 'vitest'
import { contrastRatio, parseCssColor, rgbToOklch, type Oklch, type Rgb } from '@/lib/color'
import {
  BANDS,
  DECISION_HUE,
  FALLBACK_ACCENT_HUE,
  GROUP_HUES,
  NESTED_PANEL_STEP,
  PAINT,
  STORE_HUE,
  accentHue,
  paint,
  paintHex,
} from './palette'

const TONES = ['light', 'dark'] as const
/** The accent hues the shipped `--color-ring` gives in each theme, and the fallback. */
const ACCENTS = [254.624, 264.364, FALLBACK_ACCENT_HUE]
const HUES = [...GROUP_HUES, DECISION_HUE, STORE_HUE, ...ACCENTS]

const hueDistance = (a: number, b: number) => {
  const d = Math.abs(a - b) % 360
  return d > 180 ? 360 - d : d
}

describe('where a colour lands', () => {
  it.each(TONES)('puts every colour it paints inside the band an author colour of the same role lands in (%s)', (tone) => {
    // One idea — where a fill, a stroke, a text sits in this theme — with two users: author
    // colours are toned INTO these bands, and colours of our own are painted at a point in them.
    // If the two drifted apart, a diagram with author colours and one without would stop looking
    // like the same app.
    const shared = [
      ['fill', 'fill'],
      ['stroke', 'stroke'],
      ['text', 'text'],
      ['panel', 'block'],
    ] as const
    for (const [ours, authors] of shared) {
      const [a, b] = BANDS[tone][authors].l
      expect(PAINT[tone][ours].l, ours).toBeGreaterThanOrEqual(Math.min(a, b))
      expect(PAINT[tone][ours].l, ours).toBeLessThanOrEqual(Math.max(a, b))
      expect(PAINT[tone][ours].c, ours).toBeLessThanOrEqual(BANDS[tone][authors].c)
    }
  })

  it('keeps the hue it was asked for, and hands mermaid hex', () => {
    for (const tone of TONES) {
      for (const hue of HUES) {
        const hex = paintHex(hue, 'fill', tone)
        expect(hex).toMatch(/^#[0-9a-f]{6}$/)
        const back = rgbToOklch(parseCssColor(hex) as Rgb)
        // An 8-bit channel moves a low-chroma hue by a few degrees; groups sit 25° or more apart.
        expect(hueDistance(back.h, hue), `${tone} ${hue}`).toBeLessThan(6)
      }
    }
  })
})

describe.each(TONES)('the colours it paints, %s', (tone) => {
  it.each(HUES)('keep text legible on a node and a group title legible on its panel (hue %s, 4.5:1)', (hue) => {
    const panel = paint(hue, 'panel', tone)
    const nested: Oklch = { ...panel, l: panel.l + NESTED_PANEL_STEP[tone] }
    expect(contrastRatio(paint(hue, 'text', tone), paint(hue, 'fill', tone))).toBeGreaterThanOrEqual(4.5)
    expect(contrastRatio(paint(hue, 'title', tone), panel)).toBeGreaterThanOrEqual(4.5)
    expect(contrastRatio(paint(hue, 'title', tone), nested)).toBeGreaterThanOrEqual(4.5)
  })

  it.each(HUES)('set a node apart from the panel of its own group (hue %s)', (hue) => {
    const panel = paint(hue, 'panel', tone)
    const nested = panel.l + NESTED_PANEL_STEP[tone]
    expect(Math.abs(paint(hue, 'fill', tone).l - panel.l)).toBeGreaterThanOrEqual(0.02)
    expect(Math.abs(paint(hue, 'fill', tone).l - nested)).toBeGreaterThanOrEqual(0.02)
  })
})

describe('the hues groups get', () => {
  it('differ from one another at a glance', () => {
    for (let i = 0; i < GROUP_HUES.length; i++) {
      for (let j = i + 1; j < GROUP_HUES.length; j++) {
        expect(hueDistance(GROUP_HUES[i], GROUP_HUES[j]), `${GROUP_HUES[i]} vs ${GROUP_HUES[j]}`).toBeGreaterThanOrEqual(25)
      }
    }
  })

  it('stay clear of the accent, so a group never reads as the nodes outside every group', () => {
    for (const hue of GROUP_HUES) {
      for (const accent of ACCENTS) expect(hueDistance(hue, accent), `${hue} vs ${accent}`).toBeGreaterThanOrEqual(35)
    }
  })
})

describe('accentHue', () => {
  it("takes the app's focus-ring hue", () => {
    expect(accentHue({ l: 0.708, c: 0.165, h: 254.624 })).toBeCloseTo(254.624, 3)
  })

  it('falls back when the ring is a grey, whose hue means nothing', () => {
    expect(accentHue({ l: 0.7, c: 0.004, h: 120 })).toBe(FALLBACK_ACCENT_HUE)
  })
})
