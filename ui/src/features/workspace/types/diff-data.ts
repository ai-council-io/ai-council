// --------------------------------------------------------------------------- #
// diff-data — shape of diff payload + hunk-state delivered to DiffPanel       #
// (T6.5, P6, ADR-025).                                                         #
//                                                                             #
// Mirrors `@git-diff-view/react@^0.1`'s data prop shape (oldFile + newFile + #
// hunks: string[]) but kept independent so future bridge protocols can       #
// shape their own diff payloads without UI churn. Hunks are unified-diff    #
// strings — each starts with a `@@ -A,B +C,D @@` header.                     #
// --------------------------------------------------------------------------- #


export interface DiffFileMeta {
  fileName?: string | null
  /** Highlight.js language hint. `lang === null` → no syntax highlight. */
  fileLang?: string | null
  content?: string | null
}


export interface DiffData {
  oldFile?: DiffFileMeta
  newFile?: DiffFileMeta
  /** Each entry is a unified-diff hunk (`@@ -... +... @@\n line\n line\n…`). */
  hunks: string[]
}


/** Per-hunk lifecycle.  Reduced to a single ``pending`` value once
 *  per-file commit staging replaced the per-hunk Accept/Reject UI:
 *  every visible hunk is a working-tree edit waiting for the
 *  operator to either keep (commit) or discard (future Revert
 *  action).  Kept as a string union so the type can grow when the
 *  Revert action lands without a downstream rewrite. */
export type HunkStatus = 'pending'


export interface DiffPanelProps {
  /** Diff payload. When undefined the panel shows an em-dash empty state. */
  data?: DiffData
  /** Optional per-hunk status map keyed by hunk index. Missing entries
   *  default to ``pending``. */
  hunkStatuses?: Record<number, HunkStatus>
  /** Lock the diff to unified mode and hide the split toggle. Set by the
   *  caller for new files (untracked / ADDED) where split has no «before»
   *  side to show — split is pure horizontal waste there. Modified /
   *  renamed files keep both modes available (default ``false``). */
  forceUnified?: boolean
}
