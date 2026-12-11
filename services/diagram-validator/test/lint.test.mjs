/**
 * The fixtures are not invented: `failure-visibility.mmd` and `analysis-queue.mmd`
 * are the two entries that were actually sitting broken in the knowledge base and
 * that started this work. If either stops round-tripping, the regression is real.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

import { getParser } from '../src/mermaid.mjs'
import { validateEntry, normalizeChart, looksLikeDiagram } from '../src/lint.mjs'

const here = dirname(fileURLToPath(import.meta.url))
const fixture = (name) => readFileSync(join(here, 'fixtures', name), 'utf8')

const parse = await getParser()
const validate = (content, format = 'mermaid') => validateEntry({ content, format }, parse)
const ruleNames = (result) => result.fixes.map((f) => f.rule).sort()

test('an empty %% comment line is dropped and the chart parses', async () => {
  const result = await validate('%% head\n%%\n%% tail\nflowchart TB\n  A["x"] --> B')
  assert.equal(result.valid, true)
  assert.deepEqual(ruleNames(result), ['bare-comment'])
  assert.ok(!result.content.split('\n').some((l) => /^\s*%%\s*$/.test(l)))
})

test('a backslash-escaped quote becomes #quot; even when the chart already parses', async () => {
  // This one is why normalize is unconditional: mermaid accepts it and renders a
  // mangled label, so waiting for a parse error would let it through silently.
  const chart = 'flowchart TB\n  C["bad \\"q\\""] --> D'
  await parse(chart)  // proves the parser does NOT reject it

  const result = await validate(chart)
  assert.equal(result.valid, true)
  assert.deepEqual(ruleNames(result), ['backslash-quote'])
  assert.ok(result.content.includes('#quot;'))
  assert.ok(!result.content.includes('\\"'))
})

test("a ';' inside sequenceDiagram note text is escaped", async () => {
  const result = await validate(
    'sequenceDiagram\n  participant Q\n  Note over Q: Never returns; only continue_as_new.',
  )
  assert.equal(result.valid, true)
  assert.deepEqual(ruleNames(result), ['semicolon-in-text'])
  assert.ok(result.content.includes('#59;'))
})

test('the real failure-visibility entry is repaired and parses', async () => {
  const raw = fixture('failure-visibility.mmd')
  await assert.rejects(() => parse(raw.trim()), 'fixture must start out broken')

  const result = await validate(raw)
  assert.equal(result.valid, true, result.error?.message)
  assert.deepEqual(ruleNames(result), ['backslash-quote', 'bare-comment'])
  await parse(result.content.trim())
})

test('the real analysis-queue entry is repaired and parses', async () => {
  const raw = fixture('analysis-queue.mmd')
  await assert.rejects(() => parse(raw.trim()), 'fixture must start out broken')

  const result = await validate(raw)
  assert.equal(result.valid, true, result.error?.message)
  assert.deepEqual(ruleNames(result), ['semicolon-in-text'])
  await parse(result.content.trim())
})

test('fixing is idempotent — a repaired body needs no further fixes', async () => {
  for (const name of ['failure-visibility.mmd', 'analysis-queue.mmd']) {
    const once = await validate(fixture(name))
    const twice = await validate(once.content)
    assert.equal(twice.valid, true)
    assert.deepEqual(twice.fixes, [], `${name} was fixed twice`)
    assert.equal(twice.content, once.content, `${name} is not stable under refixing`)
  }
})

test('prose around a fence is left alone; only the fence is repaired', async () => {
  const body = [
    'Intro: it returns; then it stops.',      // a ';' in prose must survive
    'A path like C:\\"x\\" is prose too.',    // and so must a backslash-quote
    '',
    '```mermaid',
    '%%',
    'flowchart TB',
    '  A["gates on \\"UP\\""] --> B',
    '```',
    '',
    'Outro.',
  ].join('\n')

  const result = await validate(body, 'markdown')
  assert.equal(result.valid, true, result.error?.message)
  assert.deepEqual(ruleNames(result), ['backslash-quote', 'bare-comment'])

  const lines = result.content.split('\n')
  assert.equal(lines[0], 'Intro: it returns; then it stops.')
  assert.equal(lines[1], 'A path like C:\\"x\\" is prose too.')
  assert.ok(result.content.includes('#quot;UP#quot;'))
  assert.ok(result.content.endsWith('Outro.'))
})

test('a chart whose label merely mentions a fence marker is still validated as a chart', async () => {
  // Caught in production, by this feature's own documentation diagram: the fence
  // rule used to be a substring test, so a chart with "```mermaid" inside a label
  // was read as markdown-with-fences, produced zero fences, and was waved through
  // — the validator answered "renders fine" without looking at anything.
  const chart = 'flowchart TB\n  A["fence-aware: fixes each ```mermaid fence"] --> B["bad \\"q\\""]'

  const result = await validate(chart)

  assert.equal(result.valid, true)
  assert.deepEqual(ruleNames(result), ['backslash-quote'], 'the body was never inspected')
  assert.ok(!result.content.includes('\\"'))
})

test('the semicolon repair does not eat the entities the normalizer just produced', async () => {
  // The two fixes used to collide: normalize turns \" into #quot;, then repair saw the
  // ';' CLOSING that entity as in-text and escaped it — #quot; became #quot#59;, which
  // mermaid renders as the literal text `#quot;`. The author's quote was destroyed, the
  // mangled body still parsed, and it was stored as valid. Silent corruption.
  const chart = 'sequenceDiagram\n  participant A\n  participant B\n  A->>B: say \\"hi\\"; then go'

  const result = await validate(chart)

  assert.equal(result.valid, true)
  assert.ok(result.content.includes('#quot;hi#quot;'), `entity was mangled: ${result.content}`)
  assert.ok(!result.content.includes('#quot#59;'))
  // And only the ONE real in-text semicolon is escaped, so the fix count is honest.
  const semi = result.fixes.find((f) => f.rule === 'semicolon-in-text')
  assert.equal(semi.count, 1)
})

test('a repaired sequence body is stable under a second pass', async () => {
  const chart = 'sequenceDiagram\n  participant A\n  participant B\n  A->>B: say \\"hi\\"; then go'
  const once = await validate(chart)
  const twice = await validate(once.content)

  assert.deepEqual(twice.fixes, [])
  assert.equal(twice.content, once.content)
})

test('prose inside a mermaid fence is rejected, not passed off as valid markdown', async () => {
  // Markdown.tsx renders EVERY ```mermaid fence through mermaid, whatever the entry's
  // format says. So a fence full of prose cannot be rescued by downgrading the format —
  // the reader would still get a red box on an entry stamped "valid". It has to be
  // refused, with the fence named as the cause.
  const body = ['Intro.', '', '```mermaid', 'We chose gRPC because it is typed.', '```'].join('\n')

  const result = await validate(body, 'markdown')

  assert.equal(result.valid, false)
  assert.equal(result.looksLikeDiagram, false)
  assert.equal(result.fenced, true)
})

test('a bare non-diagram body reports fenced=false so the caller may downgrade it', async () => {
  const result = await validate('We chose gRPC because it is typed.')

  assert.equal(result.valid, false)
  assert.equal(result.looksLikeDiagram, false)
  assert.equal(result.fenced, false)
})

test('an unclosed fence is still validated, not answered for without looking', async () => {
  // "No closing line, no segment" meant validateEntry returned valid:true having
  // inspected nothing. The renderer, meanwhile, runs the fence to the end of the doc.
  const body = ['Intro.', '', '```mermaid', 'flowchart TB', '  A --> '].join('\n')

  const result = await validate(body, 'markdown')

  assert.equal(result.valid, false, 'the unclosed fence was never looked at')
  assert.ok(result.error.message)
})

test('a grammar error we cannot repair is reported with line, snippet and a hint', async () => {
  const result = await validate('flowchart TB\n  subgraph S\n    A --> B\n  C --> D')
  assert.equal(result.valid, false)
  assert.equal(result.looksLikeDiagram, true)
  assert.ok(result.error.message)
  assert.ok(result.error.line > 0)
  assert.match(result.error.hint, /subgraph/)
})

test('an error inside a fence is reported at its line in the entry, not in the fence', async () => {
  const body = ['Intro.', '', '```mermaid', 'flowchart TB', '  A --> ', '```'].join('\n')
  const result = await validate(body, 'markdown')
  assert.equal(result.valid, false)
  // 'flowchart TB' is entry line 4, so the offending line 5 must be reported as 5.
  assert.ok(result.error.line >= 4, `expected an entry-level line, got ${result.error.line}`)
})

test('prose mislabelled as mermaid is invalid but not diagram-shaped', async () => {
  const result = await validate('We decided to use gRPC because it is typed.')
  assert.equal(result.valid, false)
  assert.equal(result.looksLikeDiagram, false)  // caller downgrades to markdown, never rejects
})

test('markdown without a mermaid fence is not touched at all', async () => {
  const body = 'A note; with a semicolon and a \\"quote\\".'
  const result = await validate(body, 'markdown')
  assert.equal(result.valid, true)
  assert.deepEqual(result.fixes, [])
  assert.equal(result.content, body)
})

test('normalizeChart and looksLikeDiagram are pure helpers', () => {
  assert.equal(looksLikeDiagram('flowchart TB\n A --> B'), true)
  assert.equal(looksLikeDiagram('just words'), false)
  assert.deepEqual(normalizeChart('flowchart TB').fixes, [])
})
