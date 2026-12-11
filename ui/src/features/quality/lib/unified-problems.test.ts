import { describe, it, expect } from 'vitest'
import { toUnifiedProblems, categoryFacets, normalizeCategory } from './unified-problems'
import type { ArchSmellItem, FindingItem } from '@/types/api'

const smell = (over: Partial<ArchSmellItem>): ArchSmellItem => ({
  type: 'long_method',
  severity: 'medium',
  category: 'code',
  description: 'Long method',
  affected_entities: [],
  detected_in: null,
  file_path: null,
  start_line: null,
  entity_fqn: null,
  ...over,
})

const finding = (over: Partial<FindingItem>): FindingItem => ({
  source: 'sonarqube',
  rule_id: 'python:S3776',
  rule_name: null,
  severity: 'high',
  category: 'code_smell',
  message: 'complex',
  file_path: 'a.py',
  line: 12,
  ...over,
})

describe('normalizeCategory', () => {
  it('maps native "code" onto the shared "code_smell" axis', () => {
    expect(normalizeCategory('code')).toBe('code_smell')
    expect(normalizeCategory('code_smell')).toBe('code_smell')
    expect(normalizeCategory('architecture')).toBe('architecture')
    expect(normalizeCategory(null)).toBe('other')
  })
})

describe('toUnifiedProblems', () => {
  it('merges native + external into one severity-ranked list, source as metadata', () => {
    const problems = toUnifiedProblems(
      [smell({ severity: 'medium', category: 'architecture', type: 'god_class' })],
      [finding({ severity: 'critical', category: 'vulnerability', rule_id: 'secrets:S6698' })],
      { sonarqube: 'SonarQube' },
    )
    expect(problems).toHaveLength(2)
    // critical sorts first regardless of source
    expect(problems[0].source).toBe('sonarqube')
    expect(problems[0].severity).toBe('critical')
    expect(problems[0].sourceLabel).toBe('SonarQube')
    // native carries its own identity + label
    const native = problems.find((p) => p.sourceKind === 'native')!
    expect(native.source).toBe('ai-council')
    expect(native.sourceLabel).toBe('AI Council')
    expect(native.label).toBe('God Classes')
    expect(native.category).toBe('architecture')
  })

  it('normalises native code smells onto the same category as external code smells', () => {
    const problems = toUnifiedProblems(
      [smell({ category: 'code' })],
      [finding({ category: 'code_smell' })],
      {},
    )
    expect(problems.every((p) => p.category === 'code_smell')).toBe(true)
  })
})

describe('categoryFacets', () => {
  it('counts categories across sources, vulnerabilities first', () => {
    const problems = toUnifiedProblems(
      [smell({ category: 'architecture' }), smell({ category: 'code' })],
      [
        finding({ category: 'vulnerability' }),
        finding({ category: 'code_smell' }),
        finding({ category: 'bug' }),
      ],
      {},
    )
    const facets = categoryFacets(problems)
    // ordered by concern: vulnerability → bug → architecture → code_smell
    expect(facets.map((f) => f.category)).toEqual([
      'vulnerability',
      'bug',
      'architecture',
      'code_smell',
    ])
    const codeSmell = facets.find((f) => f.category === 'code_smell')!
    expect(codeSmell.label).toBe('Code Smells')
    expect(codeSmell.count).toBe(2) // native "code" + external "code_smell"
  })

  it('keeps the chip set from `base` and takes counts from `scope`', () => {
    // Cross-filtering with severity must not make chips appear and disappear.
    const base = toUnifiedProblems(
      [smell({ category: 'architecture', severity: 'high' })],
      [finding({ category: 'vulnerability', severity: 'critical' })],
      {},
    )
    const facets = categoryFacets(
      base,
      base.filter((p) => p.severity === 'high'),
    )
    expect(facets.map((f) => [f.category, f.count])).toEqual([
      ['vulnerability', 0],
      ['architecture', 1],
    ])
  })
})

describe('a review finding in the unified feed (ADR-162)', () => {
  // The shape `/findings?branch=` answers for a model finding, measured on the stand
  // 2026-09-24 (git_test, review/adr162-line-comments): the reviewer's title, its
  // judgement as the message, its free topic as category and rule, and where it came from.
  const review = (over: Partial<FindingItem> = {}): FindingItem =>
    finding({
      source: 'model',
      rule_id: 'security',
      rule_name: null,
      category: 'security',
      title: 'Shell string interpolation in tar commands is a command-injection footgun',
      message: 'Both pack and unpack build a shell command line by f-string interpolation.',
      origin: 'branch',
      file_path: 'src/git_test_cli/archive.py',
      line: 7,
      ...over,
    })

  it('is named by the reviewer’s title and carries its judgement and its origin', () => {
    const [p] = toUnifiedProblems([], [review()], {})

    expect(p.sourceKind).toBe('review')
    expect(p.sourceLabel).toBe('AI review')
    expect(p.title).toBe('Shell string interpolation in tar commands is a command-injection footgun')
    expect(p.message).toBe('Both pack and unpack build a shell command line by f-string interpolation.')
    expect(p.origin).toBe('branch')
  })

  it('shares one category chip, whatever topic the model named, and keeps the topic on the row', () => {
    const problems = toUnifiedProblems(
      [], [review({ category: 'security', rule_id: 'security' }), review({ category: 'testing', rule_id: 'testing' })], {},
    )

    expect(new Set(problems.map((p) => p.category))).toEqual(new Set(['ai_review']))
    expect(categoryFacets(problems).map((f) => f.label)).toEqual(['AI review'])
    expect(problems.map((p) => p.kind).sort()).toEqual(['security', 'testing'])
  })

  it('keeps the title out of the kind label, so grouping by kind stays by kind', () => {
    const [p] = toUnifiedProblems([], [review()], {})

    expect(p.label).toBe('Security')
    expect(p.label).not.toBe(p.title)
  })

  it('names a finding stored before titles by its topic, as the review screen does', () => {
    const [p] = toUnifiedProblems([], [review({ title: '', category: 'test-coverage' })], {})

    expect(p.title).toBe('Test coverage')
  })

  it('an external finding has no title, and a row with no origin is read as the base', () => {
    const [p] = toUnifiedProblems([], [finding({})], { sonarqube: 'SonarQube' })

    expect(p.title).toBe('')
    expect(p.sourceKind).toBe('external')
    expect(p.origin).toBe('base')
  })

  it('a native smell is from the base: smells are not read by branch', () => {
    const [p] = toUnifiedProblems([smell({})], [], {})

    expect(p.sourceKind).toBe('native')
    expect(p.origin).toBe('base')
  })
})
