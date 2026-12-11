import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { StreamingMarkdown } from './StreamingMarkdown'
import { splitStreamingBlocks } from '@/lib/streaming-blocks'

/**
 * A chat answer is readable while it streams (ADR-203).
 *
 * Measured 2026-10-12 on the AI Chat: the streaming bubble showed raw markdown — `**`, `#`,
 * backticks — until the turn ended, by design, because parsing the whole answer on every delta
 * cost more as the answer grew. Here every finished block is parsed once; a delta re-parses only
 * the block still being written.
 */

describe('splitStreamingBlocks', () => {
  it('splits on blank lines', () => {
    expect(splitStreamingBlocks('# Title\n\nFirst **para**.\n\nSecond')).toEqual([
      '# Title', 'First **para**.', 'Second',
    ])
  })

  it('keeps a fenced block whole, blank lines and all', () => {
    const text = 'Before\n\n```python\ndef a():\n\n    return 1\n```\n\nAfter'
    expect(splitStreamingBlocks(text)).toEqual([
      'Before', '```python\ndef a():\n\n    return 1\n```', 'After',
    ])
  })

  it('an unclosed fence runs to the end of the text', () => {
    expect(splitStreamingBlocks('Intro\n\n~~~\nline\n\nmore')).toEqual(['Intro', '~~~\nline\n\nmore'])
  })

  it('a shorter fence inside a longer one does not close it', () => {
    const text = '````md\n```\ninner\n```\n\nstill inside\n````\n\nout'
    expect(splitStreamingBlocks(text)).toEqual([
      '````md\n```\ninner\n```\n\nstill inside\n````', 'out',
    ])
  })
})

describe('StreamingMarkdown renders markdown while it streams', () => {
  it('bold is bold mid-stream, not asterisks', () => {
    const { container } = render(<StreamingMarkdown content={'The **organizations** domain is bro'} />)
    expect(container.querySelector('strong')).toHaveTextContent('organizations')
    expect(container).not.toHaveTextContent('**')
  })

  it('an unclosed code fence is drawn as code', () => {
    const { container } = render(<StreamingMarkdown content={'Here:\n\n```ts\nconst a = 1'} />)
    expect(container.querySelector('pre code')).toHaveTextContent('const a = 1')
  })

  it('a diagram fence stays code while the answer streams', () => {
    const { container } = render(
      <StreamingMarkdown content={'```mermaid\ngraph TD\n  A --> B\n```'} />,
    )
    expect(container.querySelector('pre code')).toHaveTextContent('graph TD')
    expect(screen.queryByText('Drawing diagram…')).not.toBeInTheDocument()
  })
})
