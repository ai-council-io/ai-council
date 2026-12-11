import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render } from '@testing-library/react'
import { StreamingMarkdown } from './StreamingMarkdown'

/**
 * The cost of a delta (ADR-203): every finished block is parsed once, a delta re-parses only the
 * block still being written. `Markdown` is replaced by a counter here; what it draws is pinned in
 * `StreamingMarkdown.test.tsx` against the real one.
 */

const parsed: string[] = []
vi.mock('./Markdown', () => ({
  Markdown: ({ content }: { content: string }) => {
    parsed.push(content)
    return <div>{content}</div>
  },
}))

describe('StreamingMarkdown parses each finished block once', () => {
  beforeEach(() => {
    parsed.length = 0
  })

  it('a delta re-parses only the block being written', () => {
    const finished = Array.from({ length: 40 }, (_, i) => `Paragraph ${i} is done.`).join('\n\n')
    const { rerender } = render(<StreamingMarkdown content={`${finished}\n\nThe last one gr`} />)
    expect(parsed).toHaveLength(41)

    for (const tail of ['ow', 'ows', 'ows on', 'ows on and on']) {
      rerender(<StreamingMarkdown content={`${finished}\n\nThe last one gr${tail}`} />)
    }
    // 41 on the first render, then ONE per delta — not 41 per delta.
    expect(parsed).toHaveLength(41 + 4)
    expect(parsed.slice(41)).toEqual([
      'The last one grow', 'The last one grows', 'The last one grows on',
      'The last one grows on and on',
    ])
  })

  it('a finished block is not parsed again when a new block opens', () => {
    const { rerender } = render(<StreamingMarkdown content={'One.\n\nTwo'} />)
    rerender(<StreamingMarkdown content={'One.\n\nTwo.\n\nThr'} />)
    expect(parsed).toEqual(['One.', 'Two', 'Two.', 'Thr'])
  })
})
