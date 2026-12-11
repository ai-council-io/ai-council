import { User } from 'lucide-react'
import type { ChatMessage } from '../types'

/**
 * Messages sent while the answer above was running, not read by Claude yet.
 *
 * They wait below the answer because that is where Claude will read them: at
 * its next step, inside the same turn, or as the next turn when this one has
 * no step left. Once Claude starts reading one it moves into the conversation
 * at the point it was read. Same vocabulary as a workspace task's queued
 * message: a dashed amber outline and a caption saying when it runs.
 */
export function QueuedMessages({ messages }: Readonly<{ messages: ChatMessage[] }>) {
  if (messages.length === 0) return null
  return (
    <ul aria-label="Messages waiting for Claude" className="space-y-3">
      {messages.map((m, i) => (
        <li
          key={m.promptRequestId ?? `queued-${i}`}
          data-testid="queued-message"
          className="flex flex-col items-end gap-1"
        >
          <span className="pr-10 text-xs font-medium text-amber-700 dark:text-amber-400">
            Queued — Claude reads it at its next step
          </span>
          <QueuedBubble message={m} />
        </li>
      ))}
    </ul>
  )
}

function QueuedBubble({ message }: Readonly<{ message: ChatMessage }>) {
  return (
    <div className="flex max-w-[80%] min-w-0 items-start gap-2">
      <div className="min-w-0 rounded-2xl rounded-tr-sm border border-dashed border-amber-500/60 bg-amber-500/[0.06] px-4 py-2.5 text-sm text-foreground">
        <div className="whitespace-pre-wrap break-words">{message.content}</div>
        {message.attachments && message.attachments.length > 0 && (
          <div className="mt-2 flex flex-wrap gap-1.5 text-xs text-muted-foreground">
            {message.attachments.map((a, j) => (
              <span key={j} className="max-w-[150px] truncate rounded-md border px-1.5 py-0.5">{a.name}</span>
            ))}
          </div>
        )}
      </div>
      <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-amber-500/10">
        <User className="h-4 w-4 text-amber-700 dark:text-amber-400" />
      </div>
    </div>
  )
}
