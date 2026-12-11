import type { ChatEvent, MentorPhaseVariant } from '../types/chat-events'

/**
 * Who is working on the running turn, read off the turn's own rows.
 *
 * What it does NOT know: anything the agent does not stream. The mentor's
 * background checks while the worker writes stream nothing and run beside the
 * worker, so they read as the agent working — which it is. A phase is the
 * mentor's only while the worker WAITS on it, and the agent announces exactly
 * those (`preparing`, `triaging`, `reviewing`).
 */
export type TurnActivity =
  | { actor: 'mentor'; phase: MentorPhaseVariant; since?: number }
  | { actor: 'agent'; thinking: boolean }
  | { actor: 'queued' }

const PHASES: ReadonlySet<string> = new Set(['preparing', 'triaging', 'reviewing'])
const WORKER_OUTPUT: ReadonlySet<string> = new Set([
  'text_delta', 'thinking_delta', 'tool_start', 'tool_result',
])

/** Rows that report on a phase without ending it. */
function passesThrough(ev: ChatEvent): boolean {
  return ev.type === 'warning' || (ev.type === 'mentor_message' && ev.variant === 'retry')
}

export function deriveTurnActivity(
  events: readonly ChatEvent[], running: boolean, started: boolean,
): TurnActivity | null {
  if (!running) return null
  let workerSpoke = false
  for (let i = events.length - 1; i >= 0; i--) {
    const ev = events[i]
    if (ev.type === 'user_message') break
    if (WORKER_OUTPUT.has(ev.type)) workerSpoke = true
    if (workerSpoke || passesThrough(ev)) continue
    if (ev.type === 'mentor_message' && PHASES.has(ev.variant)) {
      return { actor: 'mentor', phase: ev.variant as MentorPhaseVariant, since: ev.at }
    }
    if (ev.type === 'mentor_message') break
  }
  return started ? { actor: 'agent', thinking: !workerSpoke } : { actor: 'queued' }
}

const MENTOR_LABELS: Record<MentorPhaseVariant, string> = {
  preparing: "Mentor is reading the project's knowledge for your request",
  triaging: "Mentor is reviewing the agent's plan",
  reviewing: 'Mentor is reviewing the finished work',
}

export function activityLabel(activity: TurnActivity): string {
  if (activity.actor === 'mentor') return MENTOR_LABELS[activity.phase]
  if (activity.actor === 'queued') return 'Queued — waiting to start'
  return activity.thinking ? 'Agent is thinking' : 'Agent is working'
}

/** `m:ss` since `since`; null when the start is unknown or in the future. */
export function formatElapsed(since: number | undefined, now: number): string | null {
  if (since === undefined || now < since) return null
  const seconds = Math.floor((now - since) / 1000)
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`
}
