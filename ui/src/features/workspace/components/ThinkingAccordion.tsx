import { useState } from 'react'
import { ChevronDown, ChevronRight } from 'lucide-react'
import type { ThinkingDeltaEvent } from '../types/chat-events'
import { cn } from '@/lib/utils'


// --------------------------------------------------------------------------- #
// ThinkingAccordion — collapsed-by-default panel grouping consecutive       #
// thinking_delta events (T6.3, P6, ADR-025).                                  #
//                                                                             #
// UX rules:                                                                   #
//   • Collapsed by default.                                                   #
//   • Auto-OPENS when isStreaming === true AND isLatest === true.            #
//   • Auto-CLOSES once the live conditions stop holding.                     #
//   • User manual click OVERRIDES auto-state for the lifetime of the group.  #
//     Once the user collapses a streaming group, it stays collapsed even    #
//     if the stream keeps producing thinking deltas — don't fight the user. #
// --------------------------------------------------------------------------- #


export interface ThinkingAccordionProps {
  events: ThinkingDeltaEvent[]
  /** True when this group is the most recent renderable item in the
   *  stream (no later event has demoted it). */
  isLatest: boolean
  /** True when the bridge is mid-turn (caller flips off on turn_complete). */
  isStreaming: boolean
}


export function ThinkingAccordion({ events, isLatest, isStreaming }: ThinkingAccordionProps) {
  // null = follow auto-state, true/false = user override.
  const [manualOpen, setManualOpen] = useState<boolean | null>(null)

  const liveAuto = isLatest && isStreaming
  const isOpen = manualOpen ?? liveAuto

  const concatenated = events.map((e) => e.text).join('')
  const count = events.length

  function handleToggle() {
    setManualOpen(!isOpen)
  }

  return (
    <div
      data-event-type="thinking-group"
      data-testid="thinking-accordion"
      data-state={isOpen ? 'open' : 'collapsed'}
      className={cn(
        'mx-3 my-2',
        'rounded-lg border bg-muted/20',
      )}
    >
      <button
        type="button"
        data-testid="thinking-accordion-toggle"
        aria-expanded={isOpen}
        onClick={handleToggle}
        className={cn(
          'w-full flex items-center gap-2 px-3 py-1.5 text-left text-xs',
          'rounded-lg transition-colors hover:bg-muted/40',
        )}
      >
        {isOpen ? (
          <ChevronDown className="h-3 w-3 text-muted-foreground/70" />
        ) : (
          <ChevronRight className="h-3 w-3 text-muted-foreground/70" />
        )}
        <span className="font-medium text-muted-foreground">Thinking</span>
        <span className="text-muted-foreground/70">
          {count} {count === 1 ? 'part' : 'parts'}
        </span>
        {/* Live pulse — only while genuinely streaming the latest group. */}
        {liveAuto ? (
          <span
            data-testid="thinking-accordion-pulse"
            aria-hidden="true"
            className="relative ml-1 flex h-1.5 w-1.5"
          >
            <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-amber-400 opacity-75" />
            <span className="relative inline-flex h-1.5 w-1.5 rounded-full bg-amber-500" />
          </span>
        ) : null}
      </button>

      {isOpen ? (
        <div
          className={cn(
            'border-t px-3 py-2',
            'italic text-sm text-muted-foreground whitespace-pre-wrap wrap-anywhere',
          )}
          // Each delta is emitted under the same data-event-type for
          // T6.7+ replay tests that scan inside an open accordion.
        >
          <div data-event-type="thinking_delta" data-event-id={events[0]?.id}>
            {concatenated}
          </div>
        </div>
      ) : null}
    </div>
  )
}


export default ThinkingAccordion
