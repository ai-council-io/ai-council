/**
 * Where a colour lands in each of the app's themes, by the part it plays in a diagram (ADR-176).
 *
 * What it does not decide: WHICH hue a thing gets. An author's colour keeps the hue the author
 * chose (`source.ts`); a diagram with no colours of its own gets a hue per group and the app's
 * accent elsewhere (`groups.ts`, `theme.ts`). This module only says how light and how saturated
 * a colour of a given hue is drawn, so a pastel fill in one diagram is the same pastel fill in
 * every other, whoever picked the hue.
 *
 * Two tables, one idea. `BANDS` is a range per role: an author colour is placed in it by its own
 * lightness, so a stronger author fill stays the stronger tint. `PAINT` is the single point a
 * colour of ours is drawn at, chosen inside that range — `palette.test.ts` keeps it there, so the
 * two cannot drift into two looks.
 */
import { fitToSrgb, oklchToHex, type Oklch } from '@/lib/color'
import type { DiagramTone } from './theme'

/** The parts an author's colour can play: a node's fill, its stroke, its text, a block behind a sequence, a link. */
export type AuthorRole = 'fill' | 'stroke' | 'text' | 'block' | 'link'

/**
 * Where each author role lands in each theme. `l` is the lightness for an author colour that
 * was black and for one that was white; the author's own lightness picks the point between.
 * `c` caps the chroma. Text is flat: it has to be legible on every fill above (≥ 4.5:1, pinned by
 * the tests), not to echo the author's shade.
 */
export const BANDS: Record<DiagramTone, Record<AuthorRole, { l: [number, number]; c: number }>> = {
  light: {
    fill: { l: [0.9, 0.985], c: 0.05 },
    stroke: { l: [0.62, 0.78], c: 0.14 },
    text: { l: [0.3, 0.3], c: 0.07 },
    block: { l: [0.955, 0.99], c: 0.025 },
    link: { l: [0.55, 0.65], c: 0.15 },
  },
  dark: {
    fill: { l: [0.31, 0.23], c: 0.07 },
    stroke: { l: [0.72, 0.58], c: 0.14 },
    text: { l: [0.93, 0.93], c: 0.04 },
    block: { l: [0.24, 0.2], c: 0.04 },
    link: { l: [0.72, 0.6], c: 0.15 },
  },
}

/** Below this chroma an author colour is a grey, and stays one. */
const ACHROMATIC = 0.03

/** An author's colour in this theme: the author's hue, the theme's lightness and chroma. */
export function toneOf(author: Oklch, role: AuthorRole, theme: DiagramTone): Oklch {
  const { l: [atBlack, atWhite], c } = BANDS[theme][role]
  return fitToSrgb({
    l: atBlack + (atWhite - atBlack) * Math.min(1, Math.max(0, author.l)),
    c: author.c < ACHROMATIC ? 0 : Math.min(author.c, c),
    h: author.h,
  })
}

/**
 * The parts a colour of ours plays: a node's fill, stroke and text, and a group's panel, the
 * frame around it and its title.
 */
export type PaintRole = 'fill' | 'stroke' | 'text' | 'panel' | 'frame' | 'title'

export const PAINT: Record<DiagramTone, Record<PaintRole, { l: number; c: number }>> = {
  light: {
    fill: { l: 0.945, c: 0.045 },
    stroke: { l: 0.72, c: 0.12 },
    text: { l: 0.3, c: 0.06 },
    panel: { l: 0.985, c: 0.016 },
    frame: { l: 0.88, c: 0.045 },
    title: { l: 0.47, c: 0.09 },
  },
  dark: {
    fill: { l: 0.3, c: 0.06 },
    stroke: { l: 0.62, c: 0.11 },
    text: { l: 0.93, c: 0.03 },
    panel: { l: 0.215, c: 0.022 },
    frame: { l: 0.36, c: 0.055 },
    title: { l: 0.8, c: 0.07 },
  },
}

/** How much stronger the panel of a group nested inside a coloured group is drawn. */
export const NESTED_PANEL_STEP: Record<DiagramTone, number> = { light: -0.02, dark: 0.03 }

/** A colour of ours: the hue asked for, drawn at this role's point — as much of its chroma as sRGB can show. */
export function paint(hue: number, role: PaintRole, theme: DiagramTone): Oklch {
  return fitToSrgb({ ...PAINT[theme][role], h: hue })
}

export function paintHex(hue: number, role: PaintRole, theme: DiagramTone): string {
  return oklchToHex(paint(hue, role, theme))
}

/**
 * The hues groups get, in reading order: soft, told apart at a glance, and all well clear of the
 * app's accent — which is what a node outside every group is drawn in, so a group must never
 * read as one of those. More groups than hues start over.
 */
export const GROUP_HUES = [165, 300, 65, 15, 200, 135, 330, 95]

/** In a flowchart without groups, a decision (◇, ⬡) and a store (the cylinder) get a hue of their own. */
export const DECISION_HUE = 300
export const STORE_HUE = 175

/** The accent hue when the app's ring token is a grey (the shipped ring is ~255, a blue). */
export const FALLBACK_ACCENT_HUE = 258

/** The app's accent — the hue of its focus ring (`--color-ring`) — unless that ring is a grey. */
export function accentHue(ring: Oklch): number {
  return ring.c > 0.02 ? ring.h : FALLBACK_ACCENT_HUE
}
