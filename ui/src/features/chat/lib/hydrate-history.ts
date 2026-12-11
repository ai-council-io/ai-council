/**
 * What the chat renders: the persisted transcript, plus the one thing the
 * transcript cannot hold yet — a message the person has just typed and the
 * server has not been seen to take.
 *
 * The persisted rows are the single source of truth (ADR-043): the answer is
 * never written to the store, it arrives with the poll. So everything the
 * store holds comes from history, EXCEPT the optimistic echo appended at send
 * time, which must survive until the row for it lands — otherwise the poll
 * that falls between the send and the persist wipes the person's own words
 * off the screen.
 *
 * Why identity and not length. The server serves a WINDOW of the transcript
 * (the last `limit` rows, api-gateway's default 1000), so past that length a
 * new turn pushes old rows out and the folded transcript gets SHORTER as the
 * conversation grows. The rule here used to be `historyLen >= liveLen`, which
 * read that shortening as a stale refetch: once a conversation crossed the
 * window, the store stopped being hydrated for good and every answer vanished
 * the moment the live bubble was handed off (measured in production
 * 2026-10-21, 19 conversations, `knowledge/note/6c4971f1192541d3b1beaa61bc21805e`).
 * Lengths cannot answer this question — the two lists are cut at opposite
 * ends. The turn id can: a message whose turn is in the transcript is the
 * server's to render, whatever the lengths say.
 *
 * Two more things the store may hold until the transcript catches up, both from
 * a message sent while a turn ran: the echo itself (`queued` until the model
 * reads it), and the piece of the answer streamed before the model moved on to
 * it (`heldUntil`), which the bridge writes before that message's own row.
 *
 * What it does NOT do: it says nothing about rows the window dropped from the
 * TOP of the transcript. Those are simply not served, and the chat shows the
 * tail it was given.
 */
import type { ChatMessage } from '../types'

/**
 * Fold the live store into the freshly polled transcript.
 *
 * Returns `history` itself when nothing local is outstanding, so an unchanged
 * poll keeps the previous array identity.
 */
export function mergeHistoryWithPendingSends(
  history: ChatMessage[],
  live: ChatMessage[] | undefined,
): ChatMessage[] {
  if (!live?.length) return history
  const persistedTurns = new Set(
    history
      .filter((m) => m.role === 'user' && m.promptRequestId)
      .map((m) => m.promptRequestId),
  )
  // An echo is outstanding until the transcript shows the turn it was acked
  // with. Before the ack it has no turn id at all, and then it always waits:
  // a message nobody has acknowledged is the one thing we must not drop.
  const outstanding = live.filter(
    (m) => (m.pendingSend && !(m.promptRequestId && persistedTurns.has(m.promptRequestId)))
      || (m.heldUntil !== undefined && !persistedTurns.has(m.heldUntil)),
  )
  return outstanding.length === 0 ? history : [...history, ...outstanding]
}

/**
 * Split what the chat shows into the conversation and the messages still waiting
 * to be read, which render below the running answer.
 *
 * The transcript's waiting messages are every tab's, in the order the bridge took
 * them; a local echo stands in for its own row (it still holds the image bytes),
 * and one the transcript has not shown yet goes last. A message the conversation
 * already shows as read is not waiting, whichever side says so.
 */
export function separateQueued(
  messages: ChatMessage[],
  historyQueued: ChatMessage[],
): { messages: ChatMessage[]; queued: ChatMessage[] } {
  const shown = messages.filter((m) => !m.queued)
  if (shown.length === messages.length && historyQueued.length === 0) return { messages, queued: historyQueued }
  const read = new Set(shown.filter((m) => m.role === 'user').map((m) => m.promptRequestId))
  const local = new Map(messages.filter((m) => m.queued).map((m) => [m.promptRequestId, m]))
  const inHistory = new Set(historyQueued.map((m) => m.promptRequestId))
  const queued = [
    ...historyQueued.map((m) => local.get(m.promptRequestId) ?? m),
    ...[...local.values()].filter((m) => !inHistory.has(m.promptRequestId)),
  ].filter((m) => !read.has(m.promptRequestId))
  return { messages: shown, queued }
}
