/**
 * What the screen says an in-flight turn is doing.
 *
 * A pure function on purpose. The decision used to live inline in ChatPage's
 * JSX, gated on the ABSENCE of the answer bubble — and the local sender always
 * has that bubble, so the honest caption was unreachable for exactly the person
 * who had just pressed Send. Nothing could test it there; here it is one call.
 */

import type { ToolCallInfo } from '../types'

export interface TurnStatus {
  /** A turn is in flight on the conversation being looked at. */
  streaming: boolean
  /**
   * The runner has emitted something only a STARTED runner can emit.
   * Accepted-but-not-begun is the state ADR-069 I3 separated out in the
   * workspace after a person watched moving dots with nothing behind them.
   */
  started: boolean
  /** The answer bubble already carries text or tool calls. */
  hasOutput: boolean
}

/**
 * The caption under the in-flight answer bubble.
 *
 * It answers ONE question — has this turn begun — and deliberately counts
 * nothing. What is running is the tool row's job, fifteen pixels above, and two
 * counts of overlapping things in one glance is a puzzle for the reader rather
 * than information.
 */
export function turnStatusLine(status: TurnStatus): string | null {
  if (!status.streaming) return null

  // Accepted is not running, and saying "working" here is the lie this whole
  // change exists to remove. It outranks a background count: a level left over
  // from the previous turn must not make this one look busy.
  if (!status.started) return 'Queued · waiting to start'

  // Once tokens are arriving they are their own evidence; a caption repeating
  // it is noise competing with the answer.
  return status.hasOutput ? null : 'Working'
}


/** A tool call as the chat tracks it — the shape `ToolCallInfo` already has. */
interface TrackedToolCall {
  tool: string
  status: ToolCallInfo['status']
  /**
   * The tool's arguments, exactly as `ToolCallInfo` carries them.
   *
   * A sub-agent's one-line brief lives at `input.description` — NOT at a
   * top-level `description`. An optional top-level field would have type-checked
   * against `ToolCallInfo` and silently read `undefined` forever, which is the
   * shape of defect this file already carries one correction for.
   */
  input?: Record<string, unknown>
}

/**
 * The tools that ARE a sub-agent. Both names have been in service.
 *
 * Not a hand-maintained registry of "things that take a while": the question is
 * narrow and closed — which tool spawns an agent — and adding a slow tool here
 * would make the caption lie about what is running.
 */
const SUB_AGENT_TOOLS: ReadonlySet<string> = new Set(['Agent', 'Task'])

/**
 * How many sub-agents are still working.
 *
 * Counted from the tool lifecycle the chat ALREADY tracks — the same `status`
 * the tool list renders as a tick or a spinner. That correlation is by
 * `tool_use_id` and is already load-bearing on screen, which is what separates
 * it from the CLI's `task_started`/`task_notification` bookends: those the
 * vendor documents as unordered and explicitly warns against pairing.
 *
 * Measured 2026-08-27 (claude 2.1.247): a synchronous `Agent` returns its
 * tool_result on COMPLETION — 17.4 s, 16.3 s and 62.2 s on one turn — so the
 * outstanding count is a real reading of work in flight.
 *
 * What it does NOT count: an agent launched with `run_in_background`, which is
 * acknowledged at launch and therefore looks finished immediately. That case
 * has no producer on this transport.
 */
export function runningSubAgents(toolCalls: readonly TrackedToolCall[]): number {
  return toolCalls.filter(
    (c) => SUB_AGENT_TOOLS.has(c.tool) && c.status === 'running',
  ).length
}


/** The briefs the running sub-agents were given, in the words that asked. */
export function subAgentDescriptions(toolCalls: readonly TrackedToolCall[]): string[] {
  return toolCalls
    .filter((c) => SUB_AGENT_TOOLS.has(c.tool) && c.status === 'running')
    .map((c) => {
      const brief = c.input?.description
      return typeof brief === 'string' ? brief.trim() : ''
    })
    .filter((brief) => brief.length > 0)
}

/**
 * Elapsed time, as a clock rather than a spinner.
 *
 * The waiting person's question is "is this still going", and a clock answers
 * it where a spinner only asserts it. Movement is reserved for real progress,
 * and this is the only movement the surface has.
 */
export function formatElapsed(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000))
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`
}
