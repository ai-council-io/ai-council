/**
 * Every colour token used as TEXT must be readable in both themes.
 *
 * This exists because a token can be perfectly correct for one role and unreadable in
 * another, and nothing about the class name says which role you picked. `text-destructive`
 * read at 1.97:1 on a dark card for as long as dark mode has existed — 174 usages across
 * 81 files, every one of them inheriting a value that shadcn defines as a BUTTON
 * BACKGROUND. It was found by looking at a screen, which is not a mechanism.
 *
 * Two derivations keep it from becoming a list someone forgets to update:
 *
 *  - the token VALUES are parsed out of `index.css`, so the gate reads what ships;
 *  - the token ROSTER is collected from `ui/src` by scanning for `text-<token>` usages,
 *    so a token nobody writes on is not policed, and a token someone starts writing on
 *    joins the gate the moment they do.
 *
 * Pairing rule: a `-foreground` token is judged against its own surface (`card-foreground`
 * against `card`), everything else against `background` and `card`, which is where text
 * actually sits.
 *
 * ## What this gate does NOT cover, and why it is not an oversight (audit AF-153)
 *
 * It judges TOKENS. It does not judge Tailwind PALETTE classes (`text-amber-600`,
 * `text-emerald-400`), non-text elements at their lower 3:1 threshold, or text sitting
 * on an alpha fill where the background is composite. The focus ring has a separate
 * token check below. Three measurements explain the limits of the text checks:
 *
 *     883   palette text usages, 79 distinct classes  (the population)
 *     454   below 4.5:1 against `background`/`card`
 *      89   of the 130 usages with no `dark:` sibling are below even 3:1
 *     69%   of palette classes are attached to NO JSX tag — they live in helper maps,
 *           `cn(...)` calls and functions returning a class string
 *
 * A gate over that population cannot tell the three cases apart, and they need
 * different verdicts:
 *
 *     text            4.5:1
 *     a meaningful icon   3:1  (WCAG 1.4.11)
 *     a decorative icon beside its own label — exempt
 *     text on `bg-amber-500/15` — the surface is neither `background` nor `card`,
 *                                 so the pair being measured is the wrong pair
 *
 * The obvious discriminator does not hold: a capitalised JSX tag is not an icon —
 * `<Badge className="… text-amber-800">` is a component that renders TEXT — and 69% of
 * usages carry no tag to read at all. So a palette gate would flag hundreds of sites it
 * has no grounds to judge, most of them correct. **A gate that fails correct work gets
 * edited until it fails nothing**, which is worse than not having it.
 *
 * What covers the uncovered part is the browser: the project's own rule requires every UI
 * change to be looked at in Chrome against the deployed container, and a computed style
 * read off a real element knows what element it is. That is a different instrument, not a
 * weaker one — and this comment exists so that a green run here is not read as a claim
 * about colours this file never looked at.
 */
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'
import { contrastRatio as contrast, type Oklch } from '../src/lib/color'
import { INDEX_CSS as CSS, UI_SRC, themeBlocks } from './css-tokens'

/** WCAG AA for normal text. Small marks in tables are exactly the case it is written for. */
const MIN_CONTRAST = 4.5

/** Every token this codebase actually writes on something, as `text-<token>`. */
function textTokensInUse(tokens: Record<string, Oklch>): string[] {
  const names = Object.keys(tokens)
  const found = new Set<string>()

  const walk = (dir: string): void => {
    for (const entry of readdirSync(dir)) {
      if (entry.startsWith('.') || entry === 'node_modules') continue
      const full = join(dir, entry)
      if (statSync(full).isDirectory()) {
        walk(full)
        continue
      }
      if (!/\.tsx$/.test(entry) || /\.test\.tsx$/.test(entry)) continue
      const source = readFileSync(full, 'utf8')
      for (const name of names) {
        // The negative lookahead is what keeps `destructive-foreground` from also being
        // recorded as `destructive` — two tokens with two different surfaces.
        if (new RegExp(`text-${name}(?![a-z0-9-])`).test(source)) found.add(name)
      }
    }
  }
  walk(join(UI_SRC, 'features'))
  walk(join(UI_SRC, 'components'))
  return [...found].sort()
}

const { light, dark } = themeBlocks()
const inUse = textTokensInUse(light)

/**
 * Which surfaces a token has to be legible on.
 *
 * Derived it cannot be: `text-<token>` says nothing about what is behind it, and the
 * naming does not settle it either — `muted-foreground` is low-emphasis text on the PAGE,
 * not text on `muted`. So the roster stays derived from usage and the pairing is a
 * decision, with `null` meaning "deliberately unjudged" rather than "forgotten". A token
 * that reaches this gate without an entry fails it, which is the moment to make that
 * decision rather than to guess one.
 */
const SURFACES: Record<string, string[] | null> = {
  foreground: ['background', 'card'],
  'muted-foreground': ['background', 'card'],
  destructive: ['background', 'card'],
  'card-foreground': ['card'],
  'popover-foreground': ['popover'],
  'primary-foreground': ['primary'],
  'secondary-foreground': ['secondary'],
  'accent-foreground': ['accent'],
  'destructive-foreground': ['destructive-surface'],
  'destructive-surface-foreground': ['destructive-surface'],
  'sidebar-foreground': ['sidebar'],
  'sidebar-primary-foreground': ['sidebar-primary'],
  'sidebar-accent-foreground': ['sidebar-accent'],
  // Surface tokens written as INVERSE text (`bg-primary text-background`). What sits
  // behind them is chosen at the call site, so this gate has no honest pair for them —
  // saying so beats inventing `background` on `background` and calling 1.00:1 a finding.
  background: null,
  card: null,
  primary: null,
}

function surfacesFor(token: string): string[] {
  return SURFACES[token] ?? []
}

describe('theme tokens used as text', () => {
  it('finds tokens to check, so the cases below are not vacuous', () => {
    expect(inUse.length).toBeGreaterThan(3)
    expect(inUse).toContain('destructive')
  })

  it('has a pairing decision for every token in use', () => {
    const undecided = inUse.filter((token) => !(token in SURFACES))
    expect(
      undecided,
      `these tokens are written as text somewhere in ui/src and this gate does not know ` +
        `what sits behind them: ${undecided.join(', ')}. Add them to SURFACES — with ` +
        `null if the surface is genuinely a call-site decision.`,
    ).toEqual([])
  })

  for (const theme of ['light', 'dark'] as const) {
    const tokens = theme === 'light' ? light : dark
    for (const token of inUse) {
      for (const surface of surfacesFor(token)) {
        if (!tokens[surface]) continue
        it(`${theme}: text-${token} on ${surface}`, () => {
          const ratio = contrast(tokens[token], tokens[surface])
          expect(
            ratio,
            `text-${token} is ${ratio.toFixed(2)}:1 on ${surface} in ${theme} mode — ` +
              `below ${MIN_CONTRAST}:1. Fix the token in index.css rather than patching ` +
              `the call sites: this token is written in many places.`,
          ).toBeGreaterThanOrEqual(MIN_CONTRAST)
        })
      }
    }
  }
})

describe.each([['light', light], ['dark', dark]] as const)('%s focus ring', (_, tokens) => {
  it.each(['background', 'card', 'accent'] as const)('has at least 3:1 contrast on %s', (surface) => {
    expect(contrast(tokens.ring, tokens[surface])).toBeGreaterThanOrEqual(3)
  })
})

describe('native controls follow the theme', () => {
  it('the dark theme switches the colour scheme the browser draws native controls in', () => {
    // A radio, a checkbox, a <select>'s popup and the scrollbars are drawn by the browser in
    // the page's colour SCHEME, not in its tokens. The theme is a class, so the scheme has to
    // be switched with it: without it an unchecked radio on the dark page was a solid white
    // disc that read as "chosen" (ADR-165, Settings > Code review).
    const darkStart = CSS.indexOf('.dark {')
    const dark = CSS.slice(darkStart, CSS.indexOf('}', darkStart))
    expect(dark).toMatch(/color-scheme:\s*dark;/)
  })
})
