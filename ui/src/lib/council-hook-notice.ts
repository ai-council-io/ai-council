/**
 * Whether a tool result is an AI Council hook's notice rather than the tool's own failure.
 *
 * What it does NOT do: recognise a refusal written before the hooks named their sender
 * (2026-10-21) — such a refusal opens with the hook's own sentence, carries no header, and stays
 * an error; nor tell the two Council mechanisms apart (the rulebook hand-over of
 * `deliver-to-agent`, the KB-first gate of `kb-gate`) — for both, the tool did not run because
 * Council held the call on purpose, and the agent sends it again.
 *
 * Claude Code reports a PreToolUse deny as a tool error (`is_error: true`); to the person reading
 * the transcript it is not one. The shape is the hooks' own contract — the hook program's refusal
 * header (`council-hooks/src/refusal.rs`) — and `test_the_ui_tells_a_council_refusal_from_a_tool_failure` in
 * `tests/unit/test_hooks/test_a_refusal_names_its_own_sender.py` holds this copy to what those
 * hooks print.
 */

/** The first words of every Council hook refusal, after the client's prefix. */
export const COUNCIL_NOTICE_OPENING = '[AI Council hook notice'

/** The client's prefix on a hook refusal; absent in transcripts of clients before 2.1.277. */
export const CLIENT_PREFIX = /^PreToolUse:\S+ hook error:\s*/

/** What a person is told such a result is — one wording for every surface that shows one. */
export const COUNCIL_NOTICE_LABEL = 'AI Council notice'
export const COUNCIL_NOTICE_EXPLAINED =
  'AI Council held this call back to give the agent project guidance first, so the tool did not run. Not a failure.'


export function isCouncilHookNotice(isError: boolean, content: string): boolean {
  if (!isError) return false
  return content.trimStart().replace(CLIENT_PREFIX, '').startsWith(COUNCIL_NOTICE_OPENING)
}
