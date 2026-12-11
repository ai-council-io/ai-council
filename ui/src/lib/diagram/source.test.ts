import { describe, expect, it } from 'vitest'
import { contrastRatio, parseCssColor, rgbToOklch, type Oklch, type Rgb } from '@/lib/color'
import { carriesColour, escapeStrayTags, harmonizeColors, prepareSource } from './source'

describe('escapeStrayTags', () => {
  it.each([
    // Placeholders authors mean as text — mermaid's sanitiser deletes them as unknown tags.
    ['A["claude --resume <id>"]', 'A["claude --resume #lt;id#gt;"]'],
    ['FS[filesystem<br/>/clones/<project_id>]', 'FS[filesystem<br/>/clones/#lt;project_id#gt;]'],
    ['B["List<String> and Map<K, V>"]', 'B["List#lt;String#gt; and Map#lt;K, V#gt;"]'],
    ['P["payments_<src><br/>next"]', 'P["payments_#lt;src#gt;<br/>next"]'],
    // A closing tag that is not formatting is text as well.
    ['X["</id>"]', 'X["#lt;/id#gt;"]'],
    // A formatting tag carrying attributes is not the plain formatting we honour.
    ['C["<b class=x>hi</b>"]', 'C["#lt;b class=x#gt;hi</b>"]'],
    // `a<b and c>d` is a comparison, not bold.
    ['N["a<b and c>d"]', 'N["a#lt;b and c#gt;d"]'],
  ])('shows %s as written', (input, expected) => {
    expect(escapeStrayTags(input)).toBe(expected)
  })

  it.each([
    'A["one<br>two<br/>three<br />four<BR>"]',
    'A["<b>bold</b> <i>it</i> <em>e</em> <strong>s</strong> <code>c</code> <u>u</u> <s>s</s>"]',
    'A["H<sub>2</sub>O and x<sup>2</sup>, <small>s</small>, <mark>m</mark>"]',
    'class Shape\n  <<interface>> Shape',
    'state fork_state <<fork>>',
    'A --> B\nA <--> B\nA<-->B\nA -.-> B\nC ==> D',
    'Animal <|-- Duck\nA <.. B\nA <-- B',
    'A->>B: hi\nB-->>A: bye\nA<<->>B: both',
    'A["a < b"] --> B["c > d"]',
    'A["already #lt;escaped#gt;"]',
  ])('leaves %s alone', (input) => {
    expect(escapeStrayTags(input)).toBe(input)
  })

  it('does nothing more on a second pass', () => {
    const once = escapeStrayTags('A["<id> <br/> <b>x</b> List<T>"]')
    expect(escapeStrayTags(once)).toBe(once)
  })
})

/** The colour a property was set to on a line, read back as OKLCH. */
function colourOf(line: string, prop: string): Oklch {
  const m = new RegExp(`(?<![\\w-])${prop}\\s*:\\s*(#[0-9a-f]{3,8}|rgba?\\([^)]*\\))`, 'i').exec(line)
  if (!m) throw new Error(`no ${prop} in ${line}`)
  return rgbToOklch(parseCssColor(m[1]) as Rgb)
}

const hueOf = (hex: string) => rgbToOklch(parseCssColor(hex) as Rgb).h
const hueDistance = (a: number, b: number) => Math.min(Math.abs(a - b), 360 - Math.abs(a - b))

describe('harmonizeColors', () => {
  it('keeps the hue an author chose and takes lightness from the theme', () => {
    const line = 'classDef bad fill:#c0392b,stroke:#7b241c,color:#fff'
    for (const tone of ['light', 'dark'] as const) {
      const out = harmonizeColors(line, tone)
      const fill = colourOf(out, 'fill')
      expect(hueDistance(fill.h, hueOf('#c0392b'))).toBeLessThan(8)
      if (tone === 'light') expect(fill.l).toBeGreaterThan(0.88)
      else expect(fill.l).toBeLessThan(0.34)
    }
  })

  it('turns a palette drawn for dark mode into one that reads in light mode, and back', () => {
    // A real classDef from the base: navy fill, blue border, near-white text.
    const line = '  classDef ov fill:#1e3a5f,stroke:#60a5fa,color:#f4f4f5'
    const light = harmonizeColors(line, 'light')
    const dark = harmonizeColors(line, 'dark')
    expect(contrastRatio(colourOf(light, 'color'), colourOf(light, 'fill'))).toBeGreaterThanOrEqual(4.5)
    expect(contrastRatio(colourOf(dark, 'color'), colourOf(dark, 'fill'))).toBeGreaterThanOrEqual(4.5)
    expect(colourOf(light, 'fill').l).toBeGreaterThan(colourOf(dark, 'fill').l)
  })

  it('keeps text legible on every fill the base actually uses, in both themes', () => {
    const palettes = [
      'classDef dead fill:#fff0f0,stroke:#c0392b,stroke-width:2px',
      'classDef ready fill:#f0fff4,stroke:#27ae60,stroke-width:2px',
      'classDef dt fill:#2d3748,stroke:#f59e0b,color:#f4f4f5',
      'classDef fixed fill:#1f6f43,stroke:#0d3f26,color:#fff',
      'classDef key fill:#fde68a,stroke:#b45309,color:#111',
      'style R5 fill:#FF6347',
      'style L0_FS fill:#4CAF50,color:#fff',
      'style NOTE fill:#FFF9C4,color:#333,stroke-dasharray: 5 5',
    ]
    for (const tone of ['light', 'dark'] as const) {
      for (const line of palettes) {
        const out = harmonizeColors(line, tone)
        const fill = colourOf(out, 'fill')
        // A line without `color:` is drawn in the theme's own text colour.
        const text = /(?<![\w-])color\s*:/.test(out)
          ? colourOf(out, 'color')
          : tone === 'light' ? { l: 0.145, c: 0, h: 0 } : { l: 0.985, c: 0, h: 0 }
        expect(contrastRatio(text, fill), `${tone}: ${out}`).toBeGreaterThanOrEqual(4.5)
      }
    }
  })

  it('keeps a stronger author fill stronger against the canvas', () => {
    const strong = colourOf(harmonizeColors('style A fill:#1e3a5f', 'light'), 'fill')
    const soft = colourOf(harmonizeColors('style B fill:#dbeafe', 'light'), 'fill')
    expect(strong.l).toBeLessThan(soft.l)
  })

  it('keeps a grey grey', () => {
    const out = harmonizeColors('classDef n fill:#ffffff,stroke:#999999', 'light')
    expect(colourOf(out, 'fill').c).toBeLessThan(0.005)
    expect(colourOf(out, 'stroke').c).toBeLessThan(0.005)
  })

  it('touches colours only — widths, dashes and weights stay as written', () => {
    const out = harmonizeColors('classDef bad stroke:#c33,stroke-width:3px,stroke-dasharray: 4 4,font-weight:bold', 'dark')
    expect(out).toContain('stroke-width:3px')
    expect(out).toContain('stroke-dasharray: 4 4')
    expect(out).toContain('font-weight:bold')
    expect(out).not.toContain('#c33')
  })

  it('recolours link styles and sequence blocks, keeping rgb() where the grammar wants it', () => {
    const out = harmonizeColors(
      'linkStyle 0 stroke:#ff0000,stroke-width:2px\n  rect rgb(255, 240, 240)\n  rect rgba(0, 0, 255, 0.1)\n  box rgb(33,66,99) Group',
      'dark',
    )
    const [link, rect1, rect2, box] = out.split('\n')
    expect(link).toMatch(/^linkStyle 0 stroke:#[0-9a-f]{6},stroke-width:2px$/)
    expect(rect1).toMatch(/^ {2}rect rgb\(\d+, \d+, \d+\)$/)
    expect(rect2).toMatch(/^ {2}rect rgb\(\d+, \d+, \d+\)$/)
    expect(colourOf(rect1.replace('rect', 'fill:'), 'fill').l).toBeLessThan(0.3)
    expect(box).toMatch(/^ {2}box rgb\(\d+, \d+, \d+\) Group$/)
  })

  it('never rewrites a label that merely mentions a style', () => {
    const chart = 'flowchart LR\n  A["set fill:#fff in classDef"] --> B\n  B -- "style X fill:#000" --> C'
    expect(harmonizeColors(chart, 'dark')).toBe(chart)
  })

  it('resolves a colour name only through the resolver it is given, and leaves the rest', () => {
    const resolve = (name: string): Rgb | null => (name === 'lightblue' ? [173, 216, 230] : null)
    const out = harmonizeColors('classDef k fill:lightblue,stroke:none', 'light', resolve)
    expect(out).toMatch(/fill:#[0-9a-f]{6}/)
    expect(out).toContain('stroke:none')
    expect(harmonizeColors('classDef k fill:lightblue', 'light')).toBe('classDef k fill:lightblue')
  })
})

describe('prepareSource', () => {
  it('runs both passes and leaves a chart without either alone', () => {
    const plain = 'sequenceDiagram\n  A->>B: hello'
    expect(prepareSource(plain, 'light')).toBe(plain)
    const both = prepareSource('flowchart LR\n  A["<id>"]\n  style A fill:#f00', 'light')
    expect(both).toContain('#lt;id#gt;')
    expect(both).not.toContain('#f00')
  })
})

describe('carriesColour', () => {
  // An author who coloured anything chose a palette; the app adds colours of its own only to a
  // diagram that has none, so the two never mix.
  it.each([
    ['a class definition', 'flowchart LR\n  A --> B\n  classDef hot fill:#f00'],
    ['a node style', 'flowchart LR\n  A --> B\n  style A fill:#f00'],
    ['a link style', 'flowchart LR\n  A --> B\n  linkStyle 0 stroke:#f00'],
    ['a coloured block in a sequence', 'sequenceDiagram\n  rect rgb(240, 240, 255)\n    A->>B: hi\n  end'],
    ['a coloured box of participants', 'sequenceDiagram\n  box rgba(0, 0, 255, 0.1) Services\n    participant A\n  end'],
    ['a state class definition', 'stateDiagram-v2\n  [*] --> A\n  classDef bad fill:#7f1d1d'],
  ])('sees %s', (_, chart) => {
    expect(carriesColour(chart)).toBe(true)
  })

  it.each([
    ['a plain flowchart', 'flowchart TB\n  subgraph G["Group"]\n    A --> B\n  end'],
    ['a class diagram, whose `class` declares a class', 'classDiagram\n  class Repository {\n    +save()\n  }'],
    ['a label that mentions a style', 'flowchart LR\n  A["style A fill:#f00"] --> B'],
    ['a comment about styling', 'flowchart LR\n  %% style A fill:#f00\n  A --> B'],
  ])('finds none in %s', (_, chart) => {
    expect(carriesColour(chart)).toBe(false)
  })
})
