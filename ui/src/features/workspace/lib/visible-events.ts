import { KNOWN_CHAT_EVENT_TYPES, type ChatEvent } from '../types/chat-events'

const PHASE_VARIANTS: ReadonlySet<string> = new Set(['preparing', 'triaging', 'reviewing'])

/**
 * The events the transcript draws, out of everything the turn streamed.
 *
 * Left out, each on purpose:
 * - an event type this build does not know (a newer agent may stream one);
 * - the mentor's phase announcements — they name who is working in the
 *   activity line (`deriveTurnActivity`), and as cards they would be noise;
 * - a tool result whose tool never appears: the tool was a question or a plan
 *   shown as its own card. A result whose tool sits on a page not loaded yet
 *   stays out until that page loads and pairs them;
 * - a warning already shown in the same turn (the agent repeats session-start
 *   warnings on every leg of a supervised turn).
 */
export function visibleEvents(events: readonly ChatEvent[]): ChatEvent[] {
  const startedTools = new Set<string>()
  for (const ev of events) if (ev.type === 'tool_start') startedTools.add(ev.id)
  let warned = new Set<string>()
  const out: ChatEvent[] = []
  for (const ev of events) {
    if (!KNOWN_CHAT_EVENT_TYPES.has(ev.type)) continue
    if (ev.type === 'user_message') warned = new Set()
    if (ev.type === 'mentor_message' && PHASE_VARIANTS.has(ev.variant)) continue
    if (ev.type === 'tool_result' && !startedTools.has(ev.id)) continue
    if (ev.type === 'warning') {
      const key = `${ev.code}\n${ev.message}`
      if (warned.has(key)) continue
      warned.add(key)
    }
    out.push(ev)
  }
  return out
}
