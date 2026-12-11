/**
 * Streaming message bubble — the answer while it arrives.
 *
 * The text is markdown as it streams (ADR-203): `StreamingMarkdown` parses each finished block
 * once and re-parses only the block being written, so a delta costs the same at the first line
 * and the hundredth. Diagrams stay code until the turn ends. Tool calls are shown as a compact
 * summary. Once streaming completes, the finalized message is rendered by `MessageBubble`.
 */

import { Loader2 } from 'lucide-react'
import { StreamingMarkdown } from '@/components/common/StreamingMarkdown'
import { ToolCallsSummary } from './ToolCallBlock'
import { WorkingNotes } from './WorkingNotes'
import type { ChatMessage } from '../types'

interface StreamingBubbleProps {
  message: ChatMessage
}

export function StreamingBubble({ message }: StreamingBubbleProps) {
  const hasContent = message.content || (message.toolCalls && message.toolCalls.length > 0)

  return (
    <div className="flex justify-start">
      <div className="flex items-start gap-2 min-w-0 flex-1">
        <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-primary/10">
          <Loader2 className="h-4 w-4 animate-spin text-primary" />
        </div>
        <div className="rounded-2xl rounded-tl-sm border bg-card px-4 py-3 min-w-0 flex-1">
          {/* What the model said while working, then its tool calls, then the answer. */}
          <WorkingNotes notes={message.activity} />
          {message.toolCalls && message.toolCalls.length > 0 && (
            <ToolCallsSummary calls={message.toolCalls} />
          )}

          {/* Streaming text — markdown block by block (ADR-203) */}
          {message.content ? (
            <StreamingMarkdown content={message.content} caret className="break-words" />
          ) : (
            /* No text yet — show thinking indicator if no tool calls either */
            !hasContent && (
              <div className="text-sm text-muted-foreground">
                <span className="flex gap-1">
                  <span className="animate-bounce" style={{ animationDelay: '0ms' }}>.</span>
                  <span className="animate-bounce" style={{ animationDelay: '150ms' }}>.</span>
                  <span className="animate-bounce" style={{ animationDelay: '300ms' }}>.</span>
                </span>
              </div>
            )
          )}
        </div>
      </div>
    </div>
  )
}
