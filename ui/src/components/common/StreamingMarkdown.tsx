import { memo, useMemo } from 'react'
import { Markdown } from './Markdown'
import { splitStreamingBlocks } from '@/lib/streaming-blocks'
import { cn } from '@/lib/utils'

/** One block, parsed once: its text does not change after the next block opens. */
const Block = memo(function Block({ text }: Readonly<{ text: string }>) {
  // Diagrams stay code while the answer streams: a half-written diagram does not parse.
  return <Markdown content={text} relaxed disableMermaid />
})

/**
 * The blinking caret at the end of what has arrived: after the last element of the last block —
 * inside a paragraph it sits at the end of the text, as the plain-text bubble's did.
 */
const CARET = [
  "[&>div:last-child>*:last-child]:after:content-['']",
  '[&>div:last-child>*:last-child]:after:ml-0.5 [&>div:last-child>*:last-child]:after:inline-block',
  '[&>div:last-child>*:last-child]:after:h-4 [&>div:last-child>*:last-child]:after:w-1.5',
  '[&>div:last-child>*:last-child]:after:align-text-bottom',
  '[&>div:last-child>*:last-child]:after:bg-primary/60',
  '[&>div:last-child>*:last-child]:after:animate-pulse',
  'motion-reduce:[&>div:last-child>*:last-child]:after:animate-none',
].join(' ')

interface StreamingMarkdownProps {
  content: string
  className?: string
  /** Show the caret after the last character that has arrived. */
  caret?: boolean
}

/**
 * Markdown for a message that is still arriving (ADR-203) — the shared `Markdown` per block,
 * not a renderer of its own.
 *
 * Parsing the whole answer on every delta grows with the answer; here a finished block is parsed
 * once and a delta re-parses only the last block, so the cost of a delta does not grow. Until
 * ADR-203 the streaming bubble showed plain text for that reason, and a reader saw raw `**`, `#`
 * and backticks until the turn ended.
 */
export function StreamingMarkdown({ content, className, caret = false }: Readonly<StreamingMarkdownProps>) {
  const blocks = useMemo(() => splitStreamingBlocks(content), [content])
  return (
    <div className={cn('space-y-3', caret && CARET, className)} data-testid="streaming-markdown">
      {blocks.map((text, index) => (
        // The index is the identity: blocks only ever grow at the end.
        <Block key={index} text={text} />
      ))}
    </div>
  )
}
