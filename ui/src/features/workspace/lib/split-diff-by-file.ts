// --------------------------------------------------------------------------- #
// splitDiffByFile — multi-file unified-diff splitter (T-WD-008, ADR-034).    #
//                                                                             #
// Lives outside ``TaskDiffViewer.tsx`` so the component file only exports     #
// React components — fast-refresh stays on the component path.                #
// --------------------------------------------------------------------------- #


export interface DiffSlice {
  /** Hunks of one file, each starting with ``@@``. Used for per-hunk          *
   *  control-strip rendering.                                                 */
  hunks: string[]
  /**
   * Full per-file diff body, including the ``index ...``, ``--- a/<path>``,   *
   * ``+++ b/<path>`` preamble that ``@git-diff-view/core``'s parser needs to  *
   * recognise the entry as a unified diff (its ``parseDiffHeader`` scans for  *
   * the ``+++`` line and bails out otherwise — see                             *
   * ``node_modules/@git-diff-view/core/src/parse/diff-parse.ts``).            *
   * Empty when the file body is empty (e.g. zero-byte untracked).             */
  fullText: string
}


/**
 * Parse a multi-file unified-diff blob into a `path → slice` map.
 *
 * The wire format from ``GetTaskDiff`` concatenates per-file blocks
 * each prefixed with ``diff --git a/<path> b/<path>``.  We split on
 * those markers, pull the path from the marker, and within each
 * block split the body on ``@@`` lines to recover individual hunks.
 *
 * Untracked synthetic blocks have the same ``diff --git`` envelope
 * the agent's ``_build_untracked_blob`` synthesises, so the same
 * splitter handles them transparently.
 *
 * Robust against:
 *   * Empty input (returns empty map).
 *   * Files with no hunks (e.g. zero-byte untracked file → empty
 *     hunk list, callers render an «empty diff» placeholder).
 *   * Trailing whitespace + missing-newline-at-EOF markers.
 */
export function splitDiffByFile(rawDiff: string): Map<string, DiffSlice> {
  const out = new Map<string, DiffSlice>()
  if (!rawDiff) return out

  const headerRe = /^diff --git a\/(.+?) b\//
  const lines = rawDiff.split('\n')
  let currentPath: string | null = null
  let currentBody: string[] = []

  const flush = () => {
    if (currentPath === null) return
    const fullText = currentBody.join('\n')
    out.set(currentPath, {
      hunks: extractHunks(fullText),
      fullText,
    })
    currentBody = []
  }

  for (const line of lines) {
    const m = line.match(headerRe)
    if (m) {
      flush()
      currentPath = m[1]
      continue
    }
    if (currentPath !== null) currentBody.push(line)
  }
  flush()
  return out
}


/** Split a per-file diff body into individual ``@@``-prefixed hunks. */
function extractHunks(body: string): string[] {
  if (!body.trim()) return []
  const hunks: string[] = []
  let buf: string[] = []
  for (const line of body.split('\n')) {
    if (line.startsWith('@@')) {
      if (buf.length) hunks.push(buf.join('\n'))
      buf = [line]
    } else if (buf.length) {
      buf.push(line)
    }
  }
  if (buf.length) hunks.push(buf.join('\n'))
  return hunks
}
