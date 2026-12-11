import { describe, expect, it } from 'vitest'
import { readRegister } from './defect-register'
import { vocabularyVerdict, type ComponentVocabulary } from './component-vocabulary'

/**
 * The page's line about components outside the project's vocabulary says what `list_defects` says
 * (DF-7.3): which names a defect carries that are neither an architecture group nor a top directory,
 * and how many entries carry them — and, when there is no vocabulary to compare with, which of the two
 * reasons it is, never "none outside".
 */

function rows(...componentSets: string[][]) {
  return readRegister(
    componentSets.map((components, i) => ({
      fqn: `p::knowledge/note/${String(i).padStart(8, '0')}`,
      title: `d${i}`,
      tags: ['defect', 'defect-status-open', 'defect-severity-major', ...components.map((c) => `defect-component-${c}`)],
      created_at: null,
    })),
  ).rows
}

const vocab = (components: string[], analysed = true): ComponentVocabulary => ({
  analysed,
  groups: [],
  path_segments: [],
  components,
})

describe('vocabularyVerdict', () => {
  it('names each component outside the vocabulary with the entries that carry it', () => {
    const v = vocabularyVerdict(rows(['ui'], ['orchestrator'], ['orchestrator'], ['dev-bench']), vocab(['ui', 'graph-service']))
    expect(v).toEqual({
      state: 'read',
      outside: [
        { component: 'dev-bench', entries: 1 },
        { component: 'orchestrator', entries: 2 },
      ],
      entries: 3,
    })
  })

  it('counts every name of an entry that carries several, and the entry once', () => {
    const v = vocabularyVerdict(rows(['ui', 'nowhere', 'elsewhere']), vocab(['ui']))
    expect(v).toEqual({
      state: 'read',
      outside: [
        { component: 'elsewhere', entries: 1 },
        { component: 'nowhere', entries: 1 },
      ],
      entries: 1,
    })
  })

  it('reads an entry with no component as naming none', () => {
    expect(vocabularyVerdict(rows([]), vocab(['ui']))).toEqual({ state: 'read', outside: [], entries: 0 })
  })

  it('calls nothing foreign for a project that was never analysed', () => {
    expect(vocabularyVerdict(rows(['orchestrator']), vocab([], false))).toEqual({ state: 'unanalysed' })
  })

  it('calls nothing foreign when the vocabulary could not be read, and keeps the cause', () => {
    expect(vocabularyVerdict(rows(['orchestrator']), { unread: 'graph-service is unavailable' })).toEqual({
      state: 'unread',
      cause: 'graph-service is unavailable',
    })
  })

  it('waits while the vocabulary is still being read', () => {
    expect(vocabularyVerdict(rows(['orchestrator']), undefined)).toEqual({ state: 'reading' })
  })
})
