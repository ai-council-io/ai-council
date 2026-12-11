import { describe, expect, it } from 'vitest'
import { render } from '@testing-library/react'
import { SyntaxHighlight } from './SyntaxHighlight'
import { languageOfPath, resolveLanguage } from './syntax-language'

const CODE = ['def run():', '    cursor.execute(sql)', '    return rows'].join('\n')

function rows(container: HTMLElement) {
  return [...container.querySelectorAll<HTMLElement>('[data-line]')]
}

describe('SyntaxHighlight', () => {
  it('numbers the lines from the first line it is given', () => {
    const { container } = render(<SyntaxHighlight code={CODE} language="python" startLine={4} />)
    expect(rows(container).map((r) => r.dataset.line)).toEqual(['4', '5', '6'])
  })

  it('marks the lines a finding is about, and only those', () => {
    const { container } = render(
      <SyntaxHighlight code={CODE} language="python" startLine={4} focus={{ first: 5, last: 5 }} />,
    )
    expect(rows(container).map((r) => r.dataset.focus ?? '')).toEqual(['', 'true', ''])
  })

  it('marks the lines the change added, with a gutter sign a reader can see', () => {
    const { container } = render(
      <SyntaxHighlight code={CODE} language="python" startLine={4} added={new Set([5])} />,
    )
    const [, second, third] = rows(container)
    expect(second.dataset.added).toBe('true')
    expect(second.textContent).toContain('+')
    expect(third.dataset.added).toBeUndefined()
  })

  it('runs every row of a marked block edge to edge, so a tint reaches both borders', () => {
    // Rows left to an anonymous table shrank to the longest line: the tint of a short
    // excerpt stopped mid-block, and scrolling a long one showed untinted text
    // (measured 2026-09-24: rows 466 of 703 px, and 703 of 727). jsdom lays nothing
    // out, so the contract is pinned here and the geometry is measured in a browser.
    const { container } = render(
      <SyntaxHighlight code={CODE} language="python" startLine={4} focus={{ first: 5, last: 5 }} />,
    )
    const [first] = rows(container)
    const table = first.parentElement!
    expect(rows(container).every((r) => r.parentElement === table)).toBe(true)
    expect(table.className.split(/\s+/)).toEqual(expect.arrayContaining(['table', 'min-w-full']))
    const text = first.lastElementChild as HTMLElement
    expect(text.className.split(/\s+/)).toContain('w-full')
  })

  it('draws plain code exactly as before when nothing is marked', () => {
    const { container } = render(<SyntaxHighlight code={CODE} language="python" />)
    expect(rows(container).some((r) => r.dataset.focus || r.dataset.added)).toBe(false)
    expect(container.textContent).not.toContain('+')
  })
})

describe('languageOfPath', () => {
  it('names the language a file extension implies', () => {
    expect(languageOfPath('pkg/report/export.py')).toBe('python')
    expect(languageOfPath('ui/src/App.tsx')).toBe('tsx')
  })

  it('says it does not know rather than guessing the project default', () => {
    expect(languageOfPath('Dockerfile')).toBeNull()
    expect(languageOfPath('notes.unknownext')).toBeNull()
    // The code browser keeps its own fallback: an FQN-less unknown file is PHP there.
    expect(resolveLanguage('notes.unknownext')).toBe('php')
  })
})

describe('resolveLanguage from an FQN', () => {
  it('reads Rust off its FQN layer when there is no path', () => {
    expect(resolveLanguage(null, 'p::rust_function/app.models.User.new')).toBe('rust')
    expect(resolveLanguage(null, 'p::rust_module/app.models')).toBe('rust')
  })
})
