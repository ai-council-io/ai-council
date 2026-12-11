import { create } from 'zustand'

// ---------------------------------------------------------------------------
// workspace-store — in-memory tab-state for the /workspace surface.
//
// Persistence is owned by `workspace-persistence.ts` (IndexedDB, save on
// visibilitychange / pagehide). This file stays a plain zustand store so
// the persistence transport can swap without touching consumers.
// ---------------------------------------------------------------------------


/** Every work mode of the task page — the one list; the type is derived from it. */
export const TASK_MODES = ['chat', 'files', 'devserver', 'quality'] as const
export type TaskMode = (typeof TASK_MODES)[number]


export interface WorkspaceState {
  /** Ordered list of task ids currently open as workspace tabs. */
  openTaskIds: string[]
  /** Append an id if not already present. Blank ids are ignored. */
  openTaskTab: (id: string) => void
  /** Remove an id and any per-task UI state attached to it. */
  closeTaskTab: (id: string) => void
  /** Move the id at ``from`` to position ``to`` (dnd-kit arrayMove semantics). */
  reorderTaskTabs: (from: number, to: number) => void
  /** Hard-clear. Primarily for test isolation; no UI surface calls it today. */
  resetTabs: () => void

  /** Scroll positions per task id. Writes come from the useScrollRestore
   *  hook on scroll events; reads drive the restore path on navigation. */
  scrollPositionsByTaskId: Record<string, number>
  setScrollForTask: (taskId: string, y: number) => void
  getScrollForTask: (taskId: string) => number | undefined

  /** Active work-area mode per task id (chat vs files & commit). Default
   *  for an unseen task is `'chat'` — the most common entry path. */
  taskModeByTaskId: Record<string, TaskMode>
  setTaskMode: (taskId: string, mode: TaskMode) => void
  getTaskMode: (taskId: string) => TaskMode

  /** Whether the collapsible task-info row is expanded for a given task.
   *  Default for an unseen task is `false` (collapsed) — metadata is
   *  rarely needed during work. */
  taskInfoOpenByTaskId: Record<string, boolean>
  setTaskInfoOpen: (taskId: string, open: boolean) => void
  getTaskInfoOpen: (taskId: string) => boolean

  /** Focus mode per task id — when true, the task header / info row /
   *  mode tabs collapse into a floating mini-bar to give the chat the
   *  full viewport. Only meaningful in chat mode. */
  taskFocusModeByTaskId: Record<string, boolean>
  setTaskFocusMode: (taskId: string, on: boolean) => void
  getTaskFocusMode: (taskId: string) => boolean
}


function moveItem<T>(arr: readonly T[], from: number, to: number): T[] {
  if (arr.length === 0) return [...arr]
  const clampedFrom = Math.max(0, Math.min(from, arr.length - 1))
  const clampedTo = Math.max(0, Math.min(to, arr.length - 1))
  if (clampedFrom === clampedTo) return [...arr]
  const copy = [...arr]
  const [moved] = copy.splice(clampedFrom, 1)
  if (moved === undefined) return copy
  copy.splice(clampedTo, 0, moved)
  return copy
}


function omitKey<T>(record: Record<string, T>, key: string): Record<string, T> {
  if (!(key in record)) return record
  const next = { ...record }
  delete next[key]
  return next
}


export const useWorkspaceStore = create<WorkspaceState>()((set, get) => ({
  openTaskIds: [],
  openTaskTab: (id) => {
    if (!id) return
    set((s) =>
      s.openTaskIds.includes(id)
        ? s
        : { openTaskIds: [...s.openTaskIds, id] },
    )
  },
  closeTaskTab: (id) => {
    if (!id) return
    set((s) => ({
      openTaskIds: s.openTaskIds.filter((x) => x !== id),
      // Drop per-task UI state alongside the tab so the maps don't bloat
      // forever. If the tab is reopened later, defaults reapply.
      taskModeByTaskId: omitKey(s.taskModeByTaskId, id),
      taskInfoOpenByTaskId: omitKey(s.taskInfoOpenByTaskId, id),
      taskFocusModeByTaskId: omitKey(s.taskFocusModeByTaskId, id),
      scrollPositionsByTaskId: omitKey(s.scrollPositionsByTaskId, id),
    }))
  },
  reorderTaskTabs: (from, to) => {
    set((s) => ({ openTaskIds: moveItem(s.openTaskIds, from, to) }))
  },
  resetTabs: () => {
    set({
      openTaskIds: [],
      scrollPositionsByTaskId: {},
      taskModeByTaskId: {},
      taskInfoOpenByTaskId: {},
      taskFocusModeByTaskId: {},
    })
  },

  scrollPositionsByTaskId: {},
  setScrollForTask: (taskId, y) => {
    if (!taskId) return
    if (typeof y !== 'number' || !Number.isFinite(y) || y < 0) return
    set((s) => {
      if (s.scrollPositionsByTaskId[taskId] === y) return s
      return {
        scrollPositionsByTaskId: {
          ...s.scrollPositionsByTaskId,
          [taskId]: y,
        },
      }
    })
  },
  getScrollForTask: (taskId) => {
    const v = get().scrollPositionsByTaskId[taskId]
    return typeof v === 'number' ? v : undefined
  },

  taskModeByTaskId: {},
  setTaskMode: (taskId, mode) => {
    if (!taskId) return
    if (
      mode !== 'chat' && mode !== 'files'
      && mode !== 'devserver' && mode !== 'quality'
    ) return
    set((s) => {
      if (s.taskModeByTaskId[taskId] === mode) return s
      return {
        taskModeByTaskId: { ...s.taskModeByTaskId, [taskId]: mode },
      }
    })
  },
  getTaskMode: (taskId) => {
    const v = get().taskModeByTaskId[taskId]
    return v === 'chat' || v === 'files' || v === 'devserver' || v === 'quality'
      ? v
      : 'chat'
  },

  taskInfoOpenByTaskId: {},
  setTaskInfoOpen: (taskId, open) => {
    if (!taskId) return
    if (typeof open !== 'boolean') return
    set((s) => {
      if (s.taskInfoOpenByTaskId[taskId] === open) return s
      return {
        taskInfoOpenByTaskId: { ...s.taskInfoOpenByTaskId, [taskId]: open },
      }
    })
  },
  getTaskInfoOpen: (taskId) => {
    return get().taskInfoOpenByTaskId[taskId] === true
  },

  taskFocusModeByTaskId: {},
  setTaskFocusMode: (taskId, on) => {
    if (!taskId) return
    if (typeof on !== 'boolean') return
    set((s) => {
      if (s.taskFocusModeByTaskId[taskId] === on) return s
      return {
        taskFocusModeByTaskId: { ...s.taskFocusModeByTaskId, [taskId]: on },
      }
    })
  },
  getTaskFocusMode: (taskId) => {
    return get().taskFocusModeByTaskId[taskId] === true
  },
}))
