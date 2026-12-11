import type { FileNode, FileStatus } from '../types/file-tree'


// --------------------------------------------------------------------------- #
// build-file-tree — pure helper that turns a flat FileNode[] into a nested  #
// folder/file tree for FileTree to render (T6.6, P6, ADR-025).               #
// --------------------------------------------------------------------------- #


export interface TreeFolder {
  kind: 'folder'
  /** Last segment of the folder path (display label). */
  name: string
  /** Slash-delimited absolute path within the tree root. */
  path: string
  children: TreeNode[]
  /** Aggregate status — the worst-of-descendants per the ranking
   *  `modified > deleted > untracked > unchanged`. Drives the folder
   *  badge colour. */
  status: FileStatus
  /** Sum of line counts across all descendant files. */
  linesAdded: number
  linesRemoved: number
}


export interface TreeFile {
  kind: 'file'
  name: string
  path: string
  status: FileStatus
  linesAdded?: number
  linesRemoved?: number
}


export type TreeNode = TreeFolder | TreeFile


/** Status precedence for folder aggregation — higher index = more
 *  visually prominent badge. */
const STATUS_PRECEDENCE: Record<FileStatus, number> = {
  unchanged: 0,
  untracked: 1,
  deleted: 2,
  modified: 3,
}


export function buildFileTree(files: readonly FileNode[]): TreeNode[] {
  // Sort alphabetically up-front so descent order is stable across
  // re-renders and the visual tree reads top-to-bottom predictably.
  const sorted = [...files].sort((a, b) => a.path.localeCompare(b.path))

  // Build with folder objects keyed by path for O(N) construction.
  const root: TreeFolder = makeFolder('', '')

  for (const file of sorted) {
    const segments = file.path.split('/').filter((s) => s.length > 0)
    if (segments.length === 0) continue

    let currentFolder = root
    // Walk all segments except the last — those become folders.
    for (let i = 0; i < segments.length - 1; i++) {
      const segment = segments[i]!
      const segPath = currentFolder.path
        ? `${currentFolder.path}/${segment}`
        : segment
      let child = currentFolder.children.find(
        (c): c is TreeFolder => c.kind === 'folder' && c.name === segment,
      )
      if (!child) {
        child = makeFolder(segment, segPath)
        currentFolder.children.push(child)
      }
      currentFolder = child
    }

    // Last segment — the file leaf.
    const fileName = segments[segments.length - 1]!
    currentFolder.children.push({
      kind: 'file',
      name: fileName,
      path: file.path,
      status: file.status,
      linesAdded: file.linesAdded,
      linesRemoved: file.linesRemoved,
    })
  }

  // Aggregate folder status + line counts bottom-up.
  aggregateFolder(root)

  return root.children
}


function makeFolder(name: string, path: string): TreeFolder {
  return {
    kind: 'folder',
    name,
    path,
    children: [],
    status: 'unchanged',
    linesAdded: 0,
    linesRemoved: 0,
  }
}


function aggregateFolder(folder: TreeFolder): void {
  let worstStatus: FileStatus = 'unchanged'
  let added = 0
  let removed = 0
  for (const child of folder.children) {
    if (child.kind === 'folder') {
      aggregateFolder(child)
      added += child.linesAdded
      removed += child.linesRemoved
      if (STATUS_PRECEDENCE[child.status] > STATUS_PRECEDENCE[worstStatus]) {
        worstStatus = child.status
      }
    } else {
      added += child.linesAdded ?? 0
      removed += child.linesRemoved ?? 0
      if (STATUS_PRECEDENCE[child.status] > STATUS_PRECEDENCE[worstStatus]) {
        worstStatus = child.status
      }
    }
  }
  folder.status = worstStatus
  folder.linesAdded = added
  folder.linesRemoved = removed
}
