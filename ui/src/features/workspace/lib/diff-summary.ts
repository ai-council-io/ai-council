// --------------------------------------------------------------------------- #
// diff-summary — best-effort parser for "modified N files, +X/-Y" patterns  #
// out of a tool_result.content blob (T6.4, P6, ADR-025).                     #
//                                                                             #
// Intentionally heuristic. The bridge protocol doesn't ship a structured    #
// diff report — different runners format their result content differently.  #
// We try a few well-known shapes; if none match, return null and the caller #
// falls back to a less-specific "modified" label.                            #
// --------------------------------------------------------------------------- #


export interface DiffSummary {
  /** Optional file count — present when the result names it explicitly. */
  filesChanged?: number
  /** Lines added. 0 when not detectable but tool was edit-class. */
  linesAdded: number
  /** Lines removed. 0 when not detectable. */
  linesRemoved: number
}


/**
 * Try to extract a {filesChanged?, linesAdded, linesRemoved} summary from
 * a tool_result.content string. Returns null when nothing parseable is
 * found — callers can decide whether to render a placeholder or omit
 * the diff card entirely.
 *
 * Patterns recognised (in order of specificity):
 *
 *   1. "N files changed, +X insertions, -Y deletions"
 *   2. "N files changed, X insertions(+), Y deletions(-)"
 *   3. Simple "+X / -Y" or "+X -Y"
 *   4. Bare "X insertions" / "Y deletions"
 */
export function detectDiffSummary(content: string): DiffSummary | null {
  if (!content) return null

  const text = content.trim()

  // Probe each fragment independently — the input may carry any subset
  // of (files / +N insertions / -N deletions / compact +N/-N).
  const filesMatch = /(\d+)\s+files?\s+changed/i.exec(text)
  const insertA = /\+\s*(\d+)\s+insertion/i.exec(text)
  const insertB = /(\d+)\s+insertion/i.exec(text)
  const deleteA = /-\s*(\d+)\s+deletion/i.exec(text)
  const deleteB = /(\d+)\s+deletion/i.exec(text)
  // Compact "+X / -Y" / "+X -Y" / "+X/-Y" — used as fallback when the
  // git-style fragments don't carry insertion/deletion counts.
  const compact = /\+\s*(\d+)\s*[/\s-]?\s*-\s*(\d+)/.exec(text)

  const files = filesMatch ? parseInt(filesMatch[1]!, 10) : undefined
  let added = parseInt((insertA ?? insertB)?.[1] ?? '0', 10)
  let removed = parseInt((deleteA ?? deleteB)?.[1] ?? '0', 10)

  // If git-style insertions/deletions weren't found but a compact +N/-N
  // chip is present, take its numbers. Common when tools emit
  // `1 file changed, +5/-2` (mix of git-style files + compact counts).
  if (added === 0 && removed === 0 && compact) {
    added = parseInt(compact[1]!, 10)
    removed = parseInt(compact[2]!, 10)
  }

  if (files !== undefined || added > 0 || removed > 0) {
    return {
      filesChanged: files,
      linesAdded: added,
      linesRemoved: removed,
    }
  }

  // No git-style fragments at all — try the bare compact pattern alone.
  if (compact) {
    return {
      linesAdded: parseInt(compact[1]!, 10),
      linesRemoved: parseInt(compact[2]!, 10),
    }
  }

  return null
}
