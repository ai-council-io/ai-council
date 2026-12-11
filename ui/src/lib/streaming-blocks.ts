/** A fence line: up to three spaces, then three or more backticks or tildes. */
const FENCE = /^ {0,3}(`{3,}|~{3,})/

/**
 * A streaming answer cut into its top-level blocks: on blank lines, never inside a fenced code
 * block. The last block is the one still being written; an unclosed fence runs to the end.
 *
 * The cut is coarse on purpose — a loose list arrives as several lists while it streams. The
 * finished message is drawn whole by `MessageBubble`, so the cut decides only what is redrawn
 * per delta, never what the answer finally looks like.
 */
export function splitStreamingBlocks(text: string): string[] {
  const blocks: string[] = []
  let current: string[] = []
  let fence: string | null = null
  for (const line of text.split('\n')) {
    const marker = FENCE.exec(line)?.[1]
    if (fence === null && marker) {
      fence = marker
    } else if (
      fence !== null && marker && marker[0] === fence[0] && marker.length >= fence.length
      && line.trim() === marker
    ) {
      fence = null
    }
    if (fence === null && line.trim() === '' && !marker) {
      if (current.length) blocks.push(current.join('\n'))
      current = []
      continue
    }
    current.push(line)
  }
  if (current.length) blocks.push(current.join('\n'))
  return blocks
}
