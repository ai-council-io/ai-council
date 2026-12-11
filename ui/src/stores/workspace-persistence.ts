import type { StoreApi } from 'zustand'
import { TASK_MODES, type TaskMode, type WorkspaceState } from './workspace-store'


// --------------------------------------------------------------------------- #
// workspace-persistence — IndexedDB hydration + visibility-based auto-save   #
// for the workspace store.                                                    #
//                                                                             #
// Why IDB instead of zustand-persist + localStorage:                          #
//   • ADR-025 is explicit: "IndexedDB only for UI state (tile layout,         #
//     scroll)". localStorage is capped at ~5 MB and is synchronous; IDB is   #
//     the right transport for scroll positions + per-task UI maps.            #
//   • Save-on-visibilitychange is a different pattern from zustand-persist's #
//     per-change saves — we explicitly batch state writes to the points the  #
//     user can't see them happen (tab hide / page unload).                    #
// --------------------------------------------------------------------------- #


const DB_NAME = 'ai-council-workspace'
// v1 → v2: added `scrollPositionsByTaskId`.
// v2 → v3: added `threePaneSizes` (since removed in v4).
// v3 → v4: removed `threePaneSizes` (ThreePaneLayout was retired); added
//          `taskModeByTaskId` / `taskInfoOpenByTaskId` /
//          `taskFocusModeByTaskId` for the chat/files mode redesign.
// v4 → v5: dropped `taskInfoOpenByTaskId` from the persisted shape so
//          the task-info row reliably starts collapsed on every page
//          load — the per-task expand state is now session-only state
//          (still in the in-memory store, just not survives reloads).
// v5 → v6: dropped `rightPanelOpen` — the reserved right-hand panel was
//          removed from the workspace (2026-10-21).
// All bumps are additive on the read path — hydrate's coercion ignores
// removed fields and supplies defaults for added ones, so old records
// continue to load cleanly. `onupgradeneeded` body does nothing because
// there are no indices/cursors to rewrite.
const DB_VERSION = 6
const STORE_NAME = 'state'
const KEY = 'workspace'


/** Shape of the slice we persist.
 *
 *  ``taskInfoOpenByTaskId`` is intentionally NOT persisted — the
 *  task-info row should always start collapsed on a fresh page load,
 *  per UX intent. Within a single session the in-memory store still
 *  remembers the operator's expand toggle. */
export interface WorkspacePersistedShape {
  openTaskIds: string[]
  scrollPositionsByTaskId: Record<string, number>
  taskModeByTaskId: Record<string, TaskMode>
  taskFocusModeByTaskId: Record<string, boolean>
}


export interface WorkspaceStorage {
  get: () => Promise<WorkspacePersistedShape | null>
  set: (state: WorkspacePersistedShape) => Promise<void>
}


// --------------------------------------------------------------------------- #
// Production storage — native IndexedDB.                                     #
// --------------------------------------------------------------------------- #


function openDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, DB_VERSION)
    req.onupgradeneeded = (event) => {
      const db = req.result
      if (!db.objectStoreNames.contains(STORE_NAME)) {
        db.createObjectStore(STORE_NAME)
      }
      void event
    }
    req.onsuccess = () => resolve(req.result)
    req.onerror = () => reject(req.error)
  })
}


function idbGet(): Promise<WorkspacePersistedShape | null> {
  return openDb().then(
    (db) =>
      new Promise<WorkspacePersistedShape | null>((resolve, reject) => {
        const tx = db.transaction(STORE_NAME, 'readonly')
        const req = tx.objectStore(STORE_NAME).get(KEY)
        req.onsuccess = () => {
          const val = req.result as WorkspacePersistedShape | undefined
          resolve(val ?? null)
        }
        req.onerror = () => reject(req.error)
        tx.oncomplete = () => db.close()
      }),
  )
}


function idbSet(value: WorkspacePersistedShape): Promise<void> {
  return openDb().then(
    (db) =>
      new Promise<void>((resolve, reject) => {
        const tx = db.transaction(STORE_NAME, 'readwrite')
        tx.objectStore(STORE_NAME).put(value, KEY)
        tx.oncomplete = () => {
          db.close()
          resolve()
        }
        tx.onerror = () => reject(tx.error)
      }),
  )
}


export function createIdbStorage(): WorkspaceStorage {
  return { get: idbGet, set: idbSet }
}


// --------------------------------------------------------------------------- #
// Hydration                                                                   #
// --------------------------------------------------------------------------- #


export async function hydrateWorkspaceStore(
  store: Pick<StoreApi<WorkspaceState>, 'setState'>,
  storage: WorkspaceStorage,
): Promise<void> {
  try {
    const persisted = await storage.get()
    if (!persisted) return
    store.setState({
      // A v5 record may still carry `rightPanelOpen`; it is ignored here and
      // drops out of the blob on the next save.
      openTaskIds: Array.isArray(persisted.openTaskIds) ? persisted.openTaskIds : [],
      scrollPositionsByTaskId: coerceNumberMap(persisted.scrollPositionsByTaskId),
      taskModeByTaskId: coerceTaskModeMap(persisted.taskModeByTaskId),
      // taskInfoOpenByTaskId intentionally NOT hydrated — UX rule
      // is "collapsed on every fresh page load". Old v4 records may
      // still carry the field; we ignore it on read and overwrite on
      // save so it eventually drops out of the persisted blob.
      taskFocusModeByTaskId: coerceBoolMap(persisted.taskFocusModeByTaskId),
    })
  } catch {
    // Swallowed — the user sees the default empty workspace, which is
    // better than a white screen from an unhandled rejection.
  }
}


function coerceNumberMap(raw: unknown): Record<string, number> {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return {}
  const result: Record<string, number> = {}
  for (const [k, v] of Object.entries(raw as Record<string, unknown>)) {
    if (typeof v !== 'number' || !Number.isFinite(v) || v < 0) continue
    result[k] = v
  }
  return result
}


function coerceBoolMap(raw: unknown): Record<string, boolean> {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return {}
  const result: Record<string, boolean> = {}
  for (const [k, v] of Object.entries(raw as Record<string, unknown>)) {
    if (typeof v !== 'boolean') continue
    result[k] = v
  }
  return result
}


// Read off the store's own list: this check once held a copy of it with only
// chat and files, so a task left on Dev server or Quality reopened on Chat
// after every page load.
const KNOWN_MODES: ReadonlySet<unknown> = new Set(TASK_MODES)


function coerceTaskModeMap(raw: unknown): Record<string, TaskMode> {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return {}
  const result: Record<string, TaskMode> = {}
  for (const [k, v] of Object.entries(raw as Record<string, unknown>)) {
    if (!KNOWN_MODES.has(v)) continue
    result[k] = v as TaskMode
  }
  return result
}


// --------------------------------------------------------------------------- #
// Auto-save                                                                   #
// --------------------------------------------------------------------------- #


export interface InstallAutoSaveOptions {
  onWrite?: (state: WorkspacePersistedShape) => void
}


export function installAutoSave(
  store: Pick<StoreApi<WorkspaceState>, 'getState'>,
  storage: WorkspaceStorage,
  options: InstallAutoSaveOptions = {},
): () => void {
  async function save() {
    const state = store.getState()
    const snapshot: WorkspacePersistedShape = {
      openTaskIds: state.openTaskIds,
      scrollPositionsByTaskId: state.scrollPositionsByTaskId,
      taskModeByTaskId: state.taskModeByTaskId,
      // taskInfoOpenByTaskId omitted — see WorkspacePersistedShape JSDoc.
      taskFocusModeByTaskId: state.taskFocusModeByTaskId,
    }
    try {
      await storage.set(snapshot)
      options.onWrite?.(snapshot)
    } catch {
      // Persistence failure is silent.
    }
  }

  function onVisibilityChange() {
    if (document.visibilityState === 'hidden') {
      void save()
    }
  }

  function onPageHide() {
    void save()
  }

  document.addEventListener('visibilitychange', onVisibilityChange)
  window.addEventListener('pagehide', onPageHide)

  return () => {
    document.removeEventListener('visibilitychange', onVisibilityChange)
    window.removeEventListener('pagehide', onPageHide)
  }
}
