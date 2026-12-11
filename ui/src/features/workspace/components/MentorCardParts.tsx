import { useState } from 'react'
import { Markdown } from '@/components/common/Markdown'
import { cn } from '@/lib/utils'
import type { MentorMessageEvent } from '../types/chat-events'

const MARKDOWN_CLASS = 'text-sm text-foreground/90 leading-relaxed'

/**
 * Rows the agent wrote before the guidance row stopped repeating the request
 * carry `<request>\n\n---\n[Mentor guidance — …]\n<guidance>`. The request is
 * the bubble right above the card, so only the guidance is shown.
 */
const LEGACY_GUIDANCE_LEAD = /^[\s\S]*?\n---\n\[Mentor guidance[^\]\n]*\]\n/

function guidanceText(content: string): string {
  return content.replace(LEGACY_GUIDANCE_LEAD, '')
}

/** The text of a violet mentor card; the guidance opens collapsed. */
export function MentorCardBody({ event }: { event: MentorMessageEvent }) {
  if (event.variant !== 'improved') {
    return <Markdown content={event.content} relaxed disableMermaid className={MARKDOWN_CLASS} />
  }
  return <CollapsibleGuidance content={guidanceText(event.content)} />
}

function CollapsibleGuidance({ content }: { content: string }) {
  const [open, setOpen] = useState(false)
  return (
    <div>
      {/* The text itself fades out (a mask, not an overlay), so the edge
          matches the tinted card in either theme. */}
      <div
        className={cn(
          !open && 'max-h-40 overflow-hidden [mask-image:linear-gradient(to_bottom,black_65%,transparent)]',
        )}
      >
        <Markdown content={content} relaxed disableMermaid className={MARKDOWN_CLASS} />
      </div>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="mt-1 text-xs font-medium text-violet-700 hover:underline dark:text-violet-400"
      >
        {open ? 'Show less' : 'Show all'}
      </button>
    </div>
  )
}

/** The plan a mentor verdict was about, opened on request. */
export function PlanDisclosure({ plan }: { plan?: string }) {
  const [open, setOpen] = useState(false)
  if (!plan) return null
  return (
    <div className="space-y-1.5">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="text-xs font-medium text-foreground/70 hover:text-foreground hover:underline"
      >
        {open ? 'Hide plan' : 'Show plan'}
      </button>
      {open ? (
        <div className="max-h-[60vh] overflow-auto rounded-md border bg-background/60 px-3 py-2">
          <Markdown content={plan} relaxed />
        </div>
      ) : null}
    </div>
  )
}
