import { useMemo, useState } from 'react'
import { ChevronDown, ChevronRight, Files, FileX, Folder, FolderOpen } from 'lucide-react'
import {
  buildFileTree,
  type TreeFile,
  type TreeFolder,
  type TreeNode,
} from '../lib/build-file-tree'
import type { FileStatus, FileTreeProps } from '../types/file-tree'
import { cn } from '@/lib/utils'


// --------------------------------------------------------------------------- #
// FileTree — workspace TaskDetailPage right pane (T6.6, P6, ADR-025).        #
//                                                                             #
// VS Code Source Control style: collapsible folders + file rows with M/U/D  #
// status badges + per-file commit-staging checkboxes (when `stagedPaths`   #
// is provided).  Pure presentation: caller owns `files` + selection +      #
// staging set.                                                             #
// --------------------------------------------------------------------------- #


// Status letter badges per spec. `unchanged` carries no badge.
const STATUS_BADGE: Record<FileStatus, string | null> = {
  unchanged: null,
  modified: 'M', // working-tree edit (operator OR AI — git can't tell)
  deleted: 'D',
  untracked: 'U',
}


// Tint per status for the badge tile.
function statusBadgeClass(status: FileStatus): string {
  switch (status) {
    case 'modified':
      return 'border-amber-500/40 bg-amber-500/5 text-amber-700 dark:text-amber-400'
    case 'deleted':
      return 'border-destructive/40 bg-destructive/5 text-destructive'
    case 'untracked':
      return 'border-blue-500/40 bg-blue-500/5 text-blue-700 dark:text-blue-400'
    case 'unchanged':
      return ''
  }
}


export function FileTree({
  files,
  onSelectFile,
  selectedPath,
  stagedPaths,
  onToggleStaged,
  emptyState,
}: FileTreeProps) {
  // The list arrives already scoped, so the tree renders it whole.
  //
  // An `all` / `changed` chip pair used to sit above this, from when the tree
  // showed the WHOLE repository and `changed` was the narrowing. `FilesModePane`
  // now feeds the tree from the diff, and `mapChangeTypeToStatus` returns only
  // `deleted` / `untracked` / `modified` — never `unchanged`. So both chips
  // filtered on a predicate no production file could fail, and the two branches
  // returned identical lists every time.
  //
  // Removed rather than left as dead chrome: `all` PROMISED a whole-repository
  // view this pane does not have, directly under the scope segments (working
  // tree / commits / task total), so two stacked rows both read as the scope
  // control and only one of them was one. `unchanged` stays in `FileStatus` —
  // it is the aggregate identity of a folder with no changed descendants, which
  // is what keeps such folders collapsed.
  const tree = useMemo(() => buildFileTree(files), [files])

  // Show checkbox column only when staging callback is wired AND there
  // are committable files in the unfiltered set (otherwise the column
  // is just dead chrome on an empty / unchanged tree).
  const showStagingCheckboxes =
    onToggleStaged !== undefined
    && stagedPaths !== undefined
    && files.some((f) => f.status !== 'unchanged')

  // Counter for the header — "N of M staged" so the operator can see
  // at a glance whether their commit will be partial or whole.
  const stagedCount = useMemo(() => {
    if (!showStagingCheckboxes) return 0
    let n = 0
    for (const f of files) {
      if (f.status === 'unchanged') continue
      if (stagedPaths!.has(f.path)) n++
    }
    return n
  }, [files, stagedPaths, showStagingCheckboxes])
  const stageableCount = useMemo(
    () => files.filter((f) => f.status !== 'unchanged').length,
    [files],
  )

  if (files.length === 0) {
    return emptyState !== undefined ? <>{emptyState}</> : <FileTreeEmpty />
  }

  return (
    <div className="h-full flex flex-col overflow-hidden bg-background">
      <FileTreeHeader
        fileCount={files.length}
        stagedCount={showStagingCheckboxes ? stagedCount : undefined}
        stageableCount={showStagingCheckboxes ? stageableCount : undefined}
      />

      <nav
        aria-label="Workspace files"
        className="flex-1 overflow-y-auto py-1"
      >
        {/* `files` is non-empty here (early return above) and every file lands
            in some node, so the tree cannot be empty. The "nothing matches
            this filter" branch that used to stand here went with the filter. */}
        {tree.map((node) => (
          <TreeNodeRow
            key={node.path}
            node={node}
            depth={0}
            selectedPath={selectedPath}
            onSelectFile={onSelectFile}
            stagedPaths={showStagingCheckboxes ? stagedPaths : undefined}
            onToggleStaged={showStagingCheckboxes ? onToggleStaged : undefined}
          />
        ))}
      </nav>
    </div>
  )
}


// --------------------------------------------------------------------------- #
// Header                                                                       #
// --------------------------------------------------------------------------- #


function FileTreeHeader({
  fileCount,
  stagedCount,
  stageableCount,
}: {
  fileCount: number
  stagedCount?: number
  stageableCount?: number
}) {
  const showStagedCounter =
    stagedCount !== undefined && stageableCount !== undefined && stageableCount > 0
  return (
    <header className="shrink-0 border-b bg-muted/20">
      <div className="flex items-center justify-between gap-2 px-3 py-2 text-xs">
        <div className="flex min-w-0 items-center gap-2">
          <Files className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
          <span className="font-medium text-muted-foreground">Changed files</span>
        </div>
        <div className="flex shrink-0 items-baseline gap-2">
          {showStagedCounter ? (
            <span
              data-testid="file-tree-staged-counter"
              className={cn(
                'tabular-nums',
                stagedCount === stageableCount
                  ? 'text-emerald-700 dark:text-emerald-400'
                  : stagedCount === 0
                    ? 'text-muted-foreground/50'
                    : 'text-amber-700 dark:text-amber-400',
              )}
            >
              {stagedCount} / {stageableCount} staged
            </span>
          ) : null}
          <span className="tabular-nums text-muted-foreground">
            {fileCount} {fileCount === 1 ? 'file' : 'files'}
          </span>
        </div>
      </div>
    </header>
  )
}




// --------------------------------------------------------------------------- #
// TreeNode dispatch — folder vs file                                          #
// --------------------------------------------------------------------------- #


function TreeNodeRow({
  node,
  depth,
  selectedPath,
  onSelectFile,
  stagedPaths,
  onToggleStaged,
}: {
  node: TreeNode
  depth: number
  selectedPath?: string
  onSelectFile?: (path: string) => void
  stagedPaths?: ReadonlySet<string>
  onToggleStaged?: (paths: readonly string[], nextStaged: boolean) => void
}) {
  if (node.kind === 'folder') {
    return (
      <FolderRow
        folder={node}
        depth={depth}
        selectedPath={selectedPath}
        onSelectFile={onSelectFile}
        stagedPaths={stagedPaths}
        onToggleStaged={onToggleStaged}
      />
    )
  }
  return (
    <FileRow
      file={node}
      depth={depth}
      selected={selectedPath === node.path}
      onSelectFile={onSelectFile}
      staged={stagedPaths?.has(node.path) ?? false}
      stageable={node.status !== 'unchanged'}
      showStagingColumn={stagedPaths !== undefined}
      onToggleStaged={onToggleStaged}
    />
  )
}


// --------------------------------------------------------------------------- #
// Folder row                                                                  #
// --------------------------------------------------------------------------- #


type FolderStaging = 'none' | 'some' | 'all'


function collectStageablePaths(folder: TreeFolder): string[] {
  const out: string[] = []
  for (const child of folder.children) {
    if (child.kind === 'folder') {
      out.push(...collectStageablePaths(child))
    } else if (child.status !== 'unchanged') {
      out.push(child.path)
    }
  }
  return out
}


function deriveFolderStaging(
  folder: TreeFolder,
  stagedPaths: ReadonlySet<string>,
): { state: FolderStaging; paths: string[] } {
  const paths = collectStageablePaths(folder)
  if (paths.length === 0) return { state: 'none', paths }
  let stagedHere = 0
  for (const p of paths) if (stagedPaths.has(p)) stagedHere++
  if (stagedHere === 0) return { state: 'none', paths }
  if (stagedHere === paths.length) return { state: 'all', paths }
  return { state: 'some', paths }
}


function FolderRow({
  folder,
  depth,
  selectedPath,
  onSelectFile,
  stagedPaths,
  onToggleStaged,
}: {
  folder: TreeFolder
  depth: number
  selectedPath?: string
  onSelectFile?: (path: string) => void
  stagedPaths?: ReadonlySet<string>
  onToggleStaged?: (paths: readonly string[], nextStaged: boolean) => void
}) {
  // Auto-expand if any descendant is non-unchanged. Folder.status was
  // pre-computed by buildFileTree's bottom-up aggregation.
  const [expanded, setExpanded] = useState(folder.status !== 'unchanged')

  // Tri-state checkbox: none / some / all of this folder's stageable
  // descendants are currently in the staging set.
  const folderStaging =
    stagedPaths !== undefined
      ? deriveFolderStaging(folder, stagedPaths)
      : null

  return (
    <div>
      <div
        role="button"
        tabIndex={0}
        data-testid={`folder-row-${folder.path}`}
        onClick={() => setExpanded((x) => !x)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault()
            setExpanded((x) => !x)
          }
        }}
        className={cn(
          'group w-full flex items-center gap-2 pr-2 py-1',
          'hover:bg-muted/20 transition-colors text-left cursor-pointer',
          'focus:outline-none focus-visible:ring-1 focus-visible:ring-foreground/40',
        )}
        style={{ paddingLeft: `${0.5 + depth * 0.75}rem` }}
      >
        {folderStaging && onToggleStaged && folderStaging.paths.length > 0 ? (
          <FolderStageCheckbox
            folderPath={folder.path}
            staging={folderStaging.state}
            onToggle={() => {
              const nextStaged = folderStaging.state !== 'all'
              onToggleStaged(folderStaging.paths, nextStaged)
            }}
          />
        ) : stagedPaths !== undefined ? (
          // Spacer so the rest of the row stays aligned with sibling
          // file rows that DO carry a checkbox.
          <span className="w-4 shrink-0" />
        ) : null}
        {expanded ? (
          <ChevronDown className="h-3 w-3 shrink-0 text-muted-foreground/70" />
        ) : (
          <ChevronRight className="h-3 w-3 shrink-0 text-muted-foreground/70" />
        )}
        {expanded ? (
          <FolderOpen className="h-3 w-3 shrink-0 text-muted-foreground/60" />
        ) : (
          <Folder className="h-3 w-3 shrink-0 text-muted-foreground/60" />
        )}
        <span className="font-mono text-xs text-foreground/85 truncate min-w-0 flex-1">
          {folder.name}
        </span>
        <FolderStatsChip
          status={folder.status}
          added={folder.linesAdded}
          removed={folder.linesRemoved}
        />
      </div>
      {expanded ? (
        <div>
          {folder.children.map((child) => (
            <TreeNodeRow
              key={child.path}
              node={child}
              depth={depth + 1}
              selectedPath={selectedPath}
              onSelectFile={onSelectFile}
              stagedPaths={stagedPaths}
              onToggleStaged={onToggleStaged}
            />
          ))}
        </div>
      ) : null}
    </div>
  )
}


function FolderStatsChip({
  status,
  added,
  removed,
}: {
  status: FileStatus
  added: number
  removed: number
}) {
  const badge = STATUS_BADGE[status]
  return (
    <span className="flex items-center gap-1.5 shrink-0">
      {badge ? (
        <span
          data-status={status}
          className={cn(
            'inline-flex h-4 w-4 items-center justify-center',
            'rounded border font-mono text-[10px] font-semibold',
            statusBadgeClass(status),
          )}
        >
          {badge}
        </span>
      ) : null}
      {added > 0 || removed > 0 ? (
        <span className="font-mono text-[11px] tabular-nums">
          <span className="text-emerald-700 dark:text-emerald-400">+{added}</span>
          <span className="text-muted-foreground/40">/</span>
          <span className="text-destructive">−{removed}</span>
        </span>
      ) : null}
    </span>
  )
}


// --------------------------------------------------------------------------- #
// File row                                                                    #
// --------------------------------------------------------------------------- #


function FileRow({
  file,
  depth,
  selected,
  onSelectFile,
  staged,
  stageable,
  showStagingColumn,
  onToggleStaged,
}: {
  file: TreeFile
  depth: number
  selected: boolean
  onSelectFile?: (path: string) => void
  staged: boolean
  stageable: boolean
  showStagingColumn: boolean
  onToggleStaged?: (paths: readonly string[], nextStaged: boolean) => void
}) {
  const badge = STATUS_BADGE[file.status]
  return (
    <div
      role="button"
      tabIndex={0}
      data-testid={`file-row-${file.path}`}
      data-selected={selected ? 'true' : 'false'}
      data-staged={staged ? 'true' : 'false'}
      onClick={() => onSelectFile?.(file.path)}
      onKeyDown={(e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault()
          onSelectFile?.(file.path)
        }
      }}
      className={cn(
        'w-full flex items-center gap-2 pr-2 py-1 text-left cursor-pointer',
        'border-l-2 transition-colors',
        'focus:outline-none focus-visible:ring-1 focus-visible:ring-foreground/40',
        selected
          ? 'border-foreground bg-muted/40'
          : 'border-transparent hover:bg-muted/20',
      )}
      style={{ paddingLeft: `${0.5 + depth * 0.75}rem` }}
    >
      {showStagingColumn ? (
        stageable && onToggleStaged ? (
          <FileStageCheckbox
            filePath={file.path}
            staged={staged}
            onToggle={() => onToggleStaged([file.path], !staged)}
          />
        ) : (
          // Spacer keeps unchanged rows aligned with stageable
          // siblings — same width as the checkbox cell.
          <span className="w-4 shrink-0" />
        )
      ) : null}
      {/* Spacer matching the folder chevron+icon column width. */}
      <span className="w-6 shrink-0" />
      <span
        className={cn(
          'font-mono text-xs truncate min-w-0 flex-1',
          file.status === 'deleted'
            ? 'text-destructive line-through'
            : selected
              ? 'text-foreground'
              : 'text-foreground/80',
        )}
      >
        {file.name}
      </span>
      {badge ? (
        <span
          data-status={file.status}
          className={cn(
            'inline-flex h-4 w-4 shrink-0 items-center justify-center',
            'rounded border font-mono text-[10px] font-semibold',
            statusBadgeClass(file.status),
          )}
        >
          {badge}
        </span>
      ) : null}
      {(file.linesAdded ?? 0) > 0 || (file.linesRemoved ?? 0) > 0 ? (
        <span className="shrink-0 font-mono text-[11px] tabular-nums">
          <span className="text-emerald-700 dark:text-emerald-400">+{file.linesAdded ?? 0}</span>
          <span className="text-muted-foreground/40">/</span>
          <span className="text-destructive">−{file.linesRemoved ?? 0}</span>
        </span>
      ) : null}
    </div>
  )
}


// --------------------------------------------------------------------------- #
// Staging checkboxes — file (binary) + folder (tri-state)                     #
// --------------------------------------------------------------------------- #


function FileStageCheckbox({
  filePath,
  staged,
  onToggle,
}: {
  filePath: string
  staged: boolean
  onToggle: () => void
}) {
  return (
    <button
      type="button"
      role="checkbox"
      aria-checked={staged}
      aria-label={`stage ${filePath}`}
      data-testid={`file-stage-${filePath}`}
      data-staged={staged ? 'true' : 'false'}
      onClick={(e) => {
        e.stopPropagation()
        onToggle()
      }}
      className={cn(
        'w-4 h-4 shrink-0 inline-flex items-center justify-center',
        'border rounded-sm transition-colors',
        staged
          ? 'border-emerald-600/70 bg-emerald-500/15 text-emerald-700 dark:text-emerald-400'
          : 'border-border/70 bg-background text-transparent hover:border-foreground/50',
      )}
    >
      {staged ? (
        <svg viewBox="0 0 12 12" className="h-2.5 w-2.5" aria-hidden="true">
          <path
            d="M2.5 6.5L5 9L9.5 3.5"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.6"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      ) : null}
    </button>
  )
}


function FolderStageCheckbox({
  folderPath,
  staging,
  onToggle,
}: {
  folderPath: string
  staging: FolderStaging
  onToggle: () => void
}) {
  const ariaChecked = staging === 'all' ? true : staging === 'some' ? 'mixed' : false
  return (
    <button
      type="button"
      role="checkbox"
      aria-checked={ariaChecked}
      aria-label={`stage all in ${folderPath}`}
      data-testid={`folder-stage-${folderPath}`}
      data-staging={staging}
      onClick={(e) => {
        e.stopPropagation()
        onToggle()
      }}
      className={cn(
        'w-4 h-4 shrink-0 inline-flex items-center justify-center',
        'border rounded-sm transition-colors',
        staging === 'all'
          ? 'border-emerald-600/70 bg-emerald-500/15 text-emerald-700 dark:text-emerald-400'
          : staging === 'some'
            ? 'border-amber-600/70 bg-amber-500/15 text-amber-700 dark:text-amber-400'
            : 'border-border/70 bg-background text-transparent hover:border-foreground/50',
      )}
    >
      {staging === 'all' ? (
        <svg viewBox="0 0 12 12" className="h-2.5 w-2.5" aria-hidden="true">
          <path
            d="M2.5 6.5L5 9L9.5 3.5"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.6"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      ) : staging === 'some' ? (
        <span className="w-2 h-0.5 bg-current rounded-sm" aria-hidden="true" />
      ) : null}
    </button>
  )
}


// --------------------------------------------------------------------------- #
// Empty state                                                                  #
// --------------------------------------------------------------------------- #


function FileTreeEmpty() {
  return (
    <div className="h-full flex flex-col overflow-hidden bg-background">
      <header className="flex shrink-0 items-center gap-2 border-b bg-muted/20 px-3 py-2 text-xs">
        <Files className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
        <span className="font-medium text-muted-foreground">Changed files</span>
      </header>
      <div className="flex-1 flex items-center justify-center p-4">
        <div className="max-w-xs space-y-1 text-center">
          <FileX className="mx-auto h-6 w-6 text-muted-foreground/50" />
          <p className="text-sm font-medium">No files in this task yet</p>
          <p className="text-sm text-muted-foreground">
            Files the agent edits show up here.
          </p>
        </div>
      </div>
    </div>
  )
}


// --------------------------------------------------------------------------- #
// Filter logic                                                                #
// --------------------------------------------------------------------------- #



export default FileTree
