import type { ReactNode } from 'react'

// --------------------------------------------------------------------------- #
// file-tree — shape of file-tree payload + filter state for FileTree         #
// component (T6.6, P6, ADR-025).                                              #
//                                                                             #
// Pure types. Caller delivers a flat `files: FileNode[]` array and the      #
// component builds the nested tree internally. Three-state colouring +      #
// filter chips per ADR-025 §UI.                                              #
// --------------------------------------------------------------------------- #


/**
 * Per-file lifecycle status. Maps to VS Code Source Control vocabulary:
 *
 *   • `unchanged`  — file present in repo, no edits.
 *   • `modified`   — file present in repo, edited in the working tree
 *                    (whoever made the edit — operator or AI assistant
 *                    — is irrelevant to git's view; the operator
 *                    decides at commit time which files land via the
 *                    per-file staging checkboxes).
 *   • `deleted`    — file removed.  Renders with a strikethrough
 *                    flavour + `D` badge.
 *   • `untracked`  — new file (not yet in git index). `U` badge.
 */
export type FileStatus =
  | 'unchanged'
  | 'modified'
  | 'deleted'
  | 'untracked'


export interface FileNode {
  /** Slash-delimited path relative to the task's stand directory. */
  path: string
  status: FileStatus
  /** Optional line counts. Surfaced as `+N / −M` chip when present. */
  linesAdded?: number
  linesRemoved?: number
  /** How many files an untracked directory holds that the agent did not
   *  expand — a package store, a venv, a build output. Absent / 0 for an
   *  ordinary file.
   *
   *  This row stands for content nobody has looked at, so it stays out of
   *  the commit unless the operator ticks it themselves. */
  collapsedFileCount?: number
}


export interface FileTreeProps {
  /** Flat list of files. Order ignored — the component sorts paths
   *  alphabetically when building the nested tree. */
  files: FileNode[]
  /** Replaces the default "no files in this task" card.
   *
   *  An empty list has two very different causes that used to render
   *  identically: nothing changed, or the diff could not be fetched. The
   *  reassuring version of the second is a lie — on 2026-07-29 a task with five
   *  real edits showed "no files in this task" because the diff RPC had
   *  exceeded its budget. The parent knows which case it is; this slot lets it
   *  say so. */
  emptyState?: ReactNode
  /** Callback fired when user clicks a file row. T6.7+ wires this to
   *  focus the diff pane on the chosen file. */
  onSelectFile?: (path: string) => void
  /** Path of the currently-selected file. Drives the highlight rail. */
  selectedPath?: string
  /** Set of repo-relative paths the operator has staged for the next
   *  commit.  When provided, file rows render a checkbox; folder rows
   *  render a tri-state checkbox (none / some / all descendants
   *  staged) the operator can toggle to bulk-stage a directory.
   *  Empty Set = nothing staged; ``onToggleStaged`` lifted to the
   *  parent that drives the commit mutation.  When `undefined`, the
   *  checkbox column is hidden entirely (legacy "no per-file staging"
   *  consumers). */
  stagedPaths?: ReadonlySet<string>
  /** Toggle the staging state of a single file path or all files
   *  under a folder.  Caller updates its `stagedPaths` Set; the
   *  component is purely controlled. */
  onToggleStaged?: (paths: readonly string[], nextStaged: boolean) => void
}
