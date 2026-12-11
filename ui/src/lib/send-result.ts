/**
 * What a compose surface is told about a message it handed over — the server's
 * word, never "the frame left the browser". The composer clears only on
 * `{ok: true}`; `reason` is what the person reads on a failure, next to the text
 * they still have (convention: text a person typed is not discarded until the
 * server has taken it).
 */
export type SendResult = { ok: true } | { ok: false; reason: string }
