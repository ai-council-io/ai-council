/**
 * Display-only passes over a diagram's text, run right before mermaid draws it (ADR-176).
 *
 * What they do NOT do, first: they never change what is stored — the knowledge base keeps the
 * author's text, and "Copy source" hands back that text. They are not validation either: the
 * diagram-validator judges the stored text (ADR-054), and these passes are built so that a text
 * which parses keeps parsing (pinned over real diagrams by `corpus.test.ts`). CSS colour names
 * are recoloured only when the caller supplies a resolver; `box` colours only in `rgb()` form,
 * because there a leading word may be a name or the start of the label, and only mermaid knows.
 *
 * 1. `escapeStrayTags` — mermaid draws flowchart labels as HTML and its sanitiser DELETES a tag
 *    it does not know, so `claude --resume <id>` rendered as `claude --resume` and `List<String>`
 *    as `List`. Only `<br>` and plain formatting tags are HTML here; every other angle-bracket
 *    word becomes mermaid's own entity and is shown as written.
 * 2. `harmonizeColors` — a quarter of the base's diagrams set their own colours, some picked for
 *    a dark page, some for a light one, so one of the two themes always looked wrong. The HUE is
 *    the author's (red means trouble, green means fine); lightness and chroma are the theme's.
 */
import { oklchToHex, oklchToRgb, parseCssColor, rgbToOklch, type Oklch, type Rgb } from '@/lib/color'
import { toneOf, type AuthorRole } from './palette'
import type { DiagramTone } from './theme'

/** Resolves a CSS colour name (`lightblue`) to sRGB, or `null` when it is not one. */
export type ColorResolver = (name: string) => Rgb | null

const FORMATTING_TAG = /^<\/?(?:b|strong|i|em|u|s|sub|sup|small|code|mark)>$|^<br\s*\/?>$/i
const TAG_LIKE = /<\/?[A-Za-z][^<>\n]*>/g

export function escapeStrayTags(source: string): string {
  return source.replaceAll(TAG_LIKE, (tag: string, offset: number, whole: string) => {
    // `<<interface>>`, `<<fork>>`: mermaid's own annotation syntax, not a tag.
    if (whole[offset - 1] === '<' || whole[offset + tag.length] === '>') return tag
    if (FORMATTING_TAG.test(tag)) return tag
    return `#lt;${tag.slice(1, -1)}#gt;`
  })
}

/** An author's colour in this theme — lightness and chroma from `palette.ts`, the hue the author's. */
const tone = (rgb: Rgb, role: AuthorRole, theme: DiagramTone): Oklch => toneOf(rgbToOklch(rgb), role, theme)

const rgbText = (color: Oklch) => `rgb(${oklchToRgb(color).join(', ')})`

const STYLE_LINE = /^\s*(classDef|style|linkStyle)\s/
const STYLE_PROP = /(?<![\w-])(fill|stroke|color)(\s*:\s*)(#[0-9a-fA-F]{3,8}\b|rgba?\([^)]*\)|oklch\([^)]*\)|[a-zA-Z]+)/g
const BLOCK_LINE = /^(\s*)(rect|box)(\s+)(rgba?\([^)]*\))/

function harmonizeLine(line: string, theme: DiagramTone, resolveName: ColorResolver): string {
  const block = BLOCK_LINE.exec(line)
  if (block) {
    const rgb = parseCssColor(block[4])
    if (!rgb) return line
    // The sequence grammar takes rgb() here, not a hex literal, so the tone goes back as rgb().
    return block[1] + block[2] + block[3] + rgbText(tone(rgb, 'block', theme)) + line.slice(block[0].length)
  }

  const kind = STYLE_LINE.exec(line)?.[1]
  if (!kind) return line
  return line.replaceAll(STYLE_PROP, (whole: string, prop: string, sep: string, value: string) => {
    const rgb = /^[a-zA-Z]+$/.test(value) ? resolveName(value) : parseCssColor(value)
    if (!rgb) return whole
    const role: AuthorRole =
      prop === 'color' ? 'text' : prop === 'fill' ? 'fill' : kind === 'linkStyle' ? 'link' : 'stroke'
    return `${prop}${sep}${oklchToHex(tone(rgb, role, theme))}`
  })
}

export function harmonizeColors(source: string, theme: DiagramTone, resolveName: ColorResolver = () => null): string {
  return source
    .split('\n')
    .map((line) => harmonizeLine(line, theme, resolveName))
    .join('\n')
}

/**
 * Whether the author coloured anything: a class definition, a node or link style, a coloured
 * block or box of a sequence. Such a diagram keeps the author's palette alone — the app adds
 * colours of its own only to one that has none (`groups.ts`). Only statements count: a label or
 * a comment that merely mentions a style does not.
 */
export function carriesColour(source: string): boolean {
  return source.split('\n').some((line) => STYLE_LINE.test(line) || BLOCK_LINE.test(line))
}

/** Both passes, in the order that keeps them independent of each other. */
export function prepareSource(source: string, theme: DiagramTone, resolveName?: ColorResolver): string {
  return harmonizeColors(escapeStrayTags(source), theme, resolveName)
}
