/**
 * Guard: the README and the setup guide say what Enterprise adds exactly as the catalog does (OC-10.4).
 *
 * The catalog is the one list of paid features. The README's "Community and Enterprise" table shows
 * each paid feature with its sentence and availability. The setup guide carries, for each place the
 * catalog names, the same line the UI shows there. Both are derived from the catalog here, so a feature
 * added, renamed or moved in the catalog turns this red until the documents follow.
 *
 * What it does not see: whether a note stands in the section that talks about its place (only that the
 * guide holds it), and anything the documents say about Enterprise outside these two shapes.
 */
import { describe, expect, it } from 'vitest'
import { readFileSync, readdirSync } from 'node:fs'
import { join, resolve } from 'node:path'
import {
  EDITIONS_URL,
  ENTERPRISE_FEATURES,
  HINT_PLACES,
  TRIAL_DAYS,
  featureNames,
  featuresAt,
  type EnterpriseFeature,
} from './catalog'

// `process.cwd()`, not `import.meta.url` — see `lib/api-errors.guard.test.ts`.
const REPO = resolve(process.cwd(), '..')
const SECTION = 'Community and Enterprise'
const NOTE_START = '> Available in AI Council Enterprise: '

/** The lines of a level-2 section, up to the next level-2 heading; null when it is missing. */
function section(markdown: string, heading: string): string[] | null {
  const lines = markdown.split('\n')
  const start = lines.indexOf(`## ${heading}`)
  if (start < 0) return null
  const end = lines.findIndex((line, index) => index > start && line.startsWith('## '))
  return lines.slice(start + 1, end < 0 ? undefined : end)
}

/** What the README section gets wrong against the catalog; empty when it says the same. */
function readmeProblems(readme: string, features: readonly EnterpriseFeature[]): string[] {
  const lines = section(readme, SECTION)
  if (lines === null) return [`no "## ${SECTION}" section`]
  const problems: string[] = []
  const text = lines.join('\n')
  const rows = lines.filter((line) => line.startsWith('|'))
  const names = rows.slice(2).map((row) => row.split('**')[1] ?? row.split('|')[1])
  if (new Set(names).size !== names.length) problems.push('list each capability only once')
  const shared = rows.slice(2).filter((row) => row.endsWith('| ✅ | ✅ |'))
  const expected = [
    '| Capability | Community | Enterprise |',
    '| --- | :---: | :---: |',
    ...shared,
    ...features.map((feature) => `| **${feature.name}** — ${feature.summary} | ❌ | ✅ |`),
  ].join('\n')
  if (rows.join('\n') !== expected || !text.includes(expected)) {
    problems.push(`the comparison table differs from the catalog. Expected:\n${expected}`)
  }
  if (lines.some((line) => line.startsWith('- **'))) problems.push('keep feature descriptions in the table')
  if (!text.includes(EDITIONS_URL)) problems.push(`no link to ${EDITIONS_URL}`)
  if (!text.includes(`${TRIAL_DAYS}-day trial`)) problems.push(`no "${TRIAL_DAYS}-day trial"`)
  return problems
}

/** The line a document carries where a place's features are missing — the UI's hint, as markdown. */
function noteFor(names: readonly string[]): string {
  return `${NOTE_START}${featureNames(names)}. [Learn more](${EDITIONS_URL}).`
}

/** What the notes get wrong: a place of the catalog with no note in the guide, a note the catalog does not make. */
function noteProblems(guide: string, documents: Record<string, string>, expected: readonly string[]): string[] {
  const problems: string[] = []
  const guideLines = guide.split('\n')
  for (const note of expected) {
    const count = guideLines.filter((line) => line === note).length
    if (count !== 1) problems.push(`the setup guide holds "${note}" ${count} times, not once`)
  }
  for (const [name, text] of Object.entries(documents)) {
    for (const line of text.split('\n')) {
      if (line.startsWith(NOTE_START) && !expected.includes(line)) problems.push(`${name}: "${line}" is no place's note`)
    }
  }
  return problems
}

function catalogNotes(): string[] {
  const used = HINT_PLACES.filter((place) => featuresAt(place).length > 0)
  return used.map((place) => noteFor(featuresAt(place).map((feature) => feature.name)))
}

function docs(): Record<string, string> {
  const dir = join(REPO, 'docs')
  const found: Record<string, string> = {}
  for (const name of readdirSync(dir)) {
    if (name.endsWith('.md')) found[`docs/${name}`] = readFileSync(join(dir, name), 'utf8')
  }
  return found
}

describe('the README and the setup guide follow the editions catalog', () => {
  it('lists every Enterprise feature in the README with the site and the trial', () => {
    expect(readmeProblems(readFileSync(join(REPO, 'README.md'), 'utf8'), ENTERPRISE_FEATURES)).toEqual([])
  })

  it('notes each place of the catalog once in the setup guide, and no other note stands in docs/', () => {
    const documents = docs()
    expect(noteProblems(documents['docs/setup-guide.md'] ?? '', documents, catalogNotes())).toEqual([])
  })
})

describe('the judges name a broken document', () => {
  const features = ENTERPRISE_FEATURES.slice(0, 2)
  const rows = features.map((feature) => `| **${feature.name}** — ${feature.summary} | ❌ | ✅ |`)
  const readmeWith = (tableRows: readonly string[]) =>
    [
      '# AI Council',
      '',
      `## ${SECTION}`,
      '',
      '| Capability | Community | Enterprise |',
      '| --- | :---: | :---: |',
      '| Code graph | ✅ | ✅ |',
      ...tableRows,
      '',
      `Request a ${TRIAL_DAYS}-day trial at ${EDITIONS_URL}.`,
      '',
      '## Contributing',
      `- **Extra** — after the section, not in it`,
    ].join('\n')
  const good = readmeWith(rows)

  it('passes the README that says what the catalog says', () => {
    expect(readmeProblems(good, features)).toEqual([])
  })

  it.each([
    ['the section is missing', good.replace(`## ${SECTION}`, '## Editions')],
    ['a feature is missing', readmeWith(rows.slice(1))],
    ['a feature the catalog lacks', readmeWith([...rows, '| **Extra** — More. | ❌ | ✅ |'])],
    ['a feature appears twice', readmeWith([...rows, rows[0]])],
    ['a feature has conflicting marks', readmeWith([rows[0].replace('❌', '✅'), ...rows])],
    ['the order differs', readmeWith([...rows].reverse())],
    ['the editions are swapped', good.replace('Community | Enterprise', 'Enterprise | Community')],
    ['a paid feature is marked as shared', good.replace('❌', '✅')],
    ['a paid feature is missing from Enterprise', good.replace('❌ | ✅', '❌ | ❌')],
    [
      'the list repeats the table',
      good.replace('Request', `- **${features[0].name}** — ${features[0].summary}\n\nRequest`),
    ],
    ['a sentence differs', good.replace(features[0].summary, 'Something else.')],
    ['another site', good.replace(EDITIONS_URL, 'https://example.com/')],
    ['another trial', good.replace(`${TRIAL_DAYS}-day`, '30-day')],
  ])('names the README when %s', (_case, readme) => {
    expect(readmeProblems(readme, features)).not.toEqual([])
  })

  const notes = [noteFor(['A', 'B']), noteFor(['C'])]
  const guide = ['# Guide', notes[0], 'text', notes[1]].join('\n')

  it('passes the guide that carries each note once', () => {
    expect(noteProblems(guide, { 'docs/setup-guide.md': guide }, notes)).toEqual([])
  })

  it.each([
    ['a note is missing', guide.replace(notes[1], '')],
    ['a note stands twice', `${guide}\n${notes[0]}`],
    ['a note names another set', guide.replace(notes[1], noteFor(['C', 'D']))],
  ])('names the guide when %s', (_case, text) => {
    expect(noteProblems(text, { 'docs/setup-guide.md': text }, notes)).not.toEqual([])
  })

  it('names a note in another document that no place makes', () => {
    const other = { 'docs/troubleshooting.md': noteFor(['Z']) }
    expect(noteProblems(guide, other, notes)).not.toEqual([])
  })

  it('writes the note as the UI hint reads', () => {
    expect(noteFor(['GitLab', 'Bitbucket'])).toBe(
      `> Available in AI Council Enterprise: GitLab and Bitbucket. [Learn more](${EDITIONS_URL}).`,
    )
  })
})
