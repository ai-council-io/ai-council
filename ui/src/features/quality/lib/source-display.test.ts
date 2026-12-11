import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, it, expect } from 'vitest'
import { Cpu, Plug } from 'lucide-react'
import {
  languageLabel,
  severityBadgeClass,
  severityRank,
  sourceKindMeta,
} from './source-display'

describe('source-display visual vocabulary', () => {
  it('severityBadgeClass returns the matching class, falling back to medium', () => {
    expect(severityBadgeClass('critical')).toContain('red')
    expect(severityBadgeClass('low')).toContain('gray')
    // unknown severity falls back to the medium styling (never empty)
    expect(severityBadgeClass('weird')).toBe(severityBadgeClass('medium'))
  })

  it('severityRank orders worst-first over the whole scale, unknown last', () => {
    expect(severityRank('critical')).toBeLessThan(severityRank('high'))
    expect(severityRank('high')).toBeLessThan(severityRank('low'))
    // `info` is part of the normalized scale, so it ranks ahead of unknowns.
    expect(severityRank('low')).toBeLessThan(severityRank('info'))
    expect(severityRank('info')).toBeLessThan(severityRank('???'))
    expect(severityRank('???')).toBe(5)
  })

  it('languageLabel names every language the analysis reads (derived from its Language enum)', () => {
    const context = readFileSync(
      resolve(__dirname, '../../../../../packages/analysis-plugins/src/ai_council_plugins/context.py'), 'utf-8',
    )
    const body = /class Language\(StrEnum\):([\s\S]*?)\n\n/.exec(context)?.[1] ?? ''
    const languages = [...body.matchAll(/^\s+[A-Z]+ = "([a-z]+)"/gm)].map((m) => m[1])
    expect(languages).toContain('python')
    for (const language of languages) expect(languageLabel(language), language).not.toBe(language)
  })

  it('languageLabel maps known names and passes unknown through', () => {
    expect(languageLabel('csharp')).toBe('C#')
    expect(languageLabel('cpp')).toBe('C++')
    expect(languageLabel('python')).toBe('Python')
    expect(languageLabel('cobol')).toBe('cobol')
  })

  it('sourceKindMeta gives native vs external a distinct identity', () => {
    expect(sourceKindMeta('native')).toMatchObject({ Icon: Cpu, badgeVariant: 'secondary' })
    expect(sourceKindMeta('external')).toMatchObject({ Icon: Plug, badgeVariant: 'outline' })
  })
})
