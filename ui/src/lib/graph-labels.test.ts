import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import { MODULE_LABELS, PACKAGE_LABELS } from './graph-labels'

/**
 * The UI's copy of the label families is checked against the backend registry it mirrors,
 * read from its source: a language registered there and not here fails the build instead of
 * dropping out of the header search, the overview's package count and the graph's colours.
 */
const LABELS_PY = resolve(__dirname, '../../../packages/shared/src/ai_council_shared/graph_labels.py')

function labelsIn(constName: string): string[] {
  const source = readFileSync(LABELS_PY, 'utf-8')
  const block = new RegExp(`${constName}[^=]*=\\s*frozenset\\(\\{([^}]*)\\}\\)`).exec(source)
  if (!block) throw new Error(`${constName} not found in ${LABELS_PY}`)
  return [...block[1].matchAll(/"([^"]+)"/g)].map((m) => m[1])
}

describe('the label families are the backend registry', () => {
  it('reads the real registry', () => {
    expect(labelsIn('PACKAGE_LABELS')).toContain('PythonPackage')
    expect(labelsIn('MODULE_LABELS')).toContain('TSModule')
  })

  it('lists every package label the backend writes, and no other', () => {
    expect([...PACKAGE_LABELS].sort()).toEqual(labelsIn('PACKAGE_LABELS').sort())
  })

  it('lists every module label the backend writes, and no other', () => {
    expect([...MODULE_LABELS].sort()).toEqual(labelsIn('MODULE_LABELS').sort())
  })
})
