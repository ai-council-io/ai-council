import { useCallback, useEffect, useMemo, useRef } from 'react'
import { Outlet, useLocation, useNavigate } from 'react-router'
import { WorkspaceSidebar } from './WorkspaceSidebar'
import { TileBar } from './TileBar'
import { CommandPalette } from './CommandPalette'
import { QuickOpenPalette } from './QuickOpenPalette'
import { useCmdK } from '../lib/use-cmd-k'
import { useCmdP } from '../lib/use-cmd-p'
import { useCmdDigit } from '../lib/use-cmd-digit'
import { useScrollRestore } from '../lib/use-scroll-restore'
import { useWorkspaceStore } from '@/stores/workspace-store'
import {
  createIdbStorage,
  hydrateWorkspaceStore,
  installAutoSave,
} from '@/stores/workspace-persistence'


// --------------------------------------------------------------------------- #
// WorkspaceLayout — the shell of every /workspace/* page (T5.2, ADR-025).      #
//                                                                             #
// From the lg breakpoint: the task list (WorkspaceSidebar) beside the page.   #
// Below it the list is hidden and the page takes the whole width — the hub is #
// the list there, and a task has the phone's full width to itself.           #
// The right-hand panel once reserved here for conventions and knowledge never #
// received content and was removed with its state (2026-10-21).               #
// --------------------------------------------------------------------------- #


export function WorkspaceLayout() {
  // Hydrate from IDB on first mount, then install the visibilitychange/
  // pagehide auto-save. The storage handle is stable across renders so
  // the effect fires exactly once. If hydration races with the user
  // typing Cmd+P between mount and hydrate resolution, the in-memory
  // state wins (hydrateWorkspaceStore only merges when persisted state
  // is non-null — see its docstring).
  const storage = useMemo(() => createIdbStorage(), [])
  useEffect(() => {
    void hydrateWorkspaceStore(useWorkspaceStore, storage)
    const cleanup = installAutoSave(useWorkspaceStore, storage)
    return cleanup
  }, [storage])

  // Cmd+K / Ctrl+K launches the command palette. The hook owns the
  // state + window keydown listener; this component only hands off
  // open/onOpenChange props.
  const palette = useCmdK()
  // Cmd+P / Ctrl+P launches quick-open for currently-open task tabs
  // (T5.5). Separate hook on purpose — different shortcut, different
  // surface, different cognitive model. See the T5.4 knowledge note.
  const quickOpen = useCmdP()

  // Cmd+1..Cmd+9 jumps to the n-th open tab in the workspace store (T5.6).
  // No-op when the position is empty — keeps the shortcut cheap to mash.
  const navigate = useNavigate()
  const handleTileDigit = useCallback(
    (digit: number) => {
      const ids = useWorkspaceStore.getState().openTaskIds
      const id = ids[digit - 1]
      if (!id) return
      navigate(`/workspace/tasks/${encodeURIComponent(id)}`)
    },
    [navigate],
  )
  useCmdDigit(handleTileDigit)

  // Scroll-position capture + restore per active task (T5.7.b). Parse the
  // active task id off the pathname — same pattern as TileBar. On hub /
  // new-task routes the key is undefined and useScrollRestore is a no-op.
  const location = useLocation()
  const activeTaskId = useMemo(() => {
    const match = location.pathname.match(/^\/workspace\/tasks\/([^/]+)/)
    return match ? decodeURIComponent(match[1]!) : undefined
  }, [location.pathname])
  const outletWrapperRef = useRef<HTMLDivElement | null>(null)
  useScrollRestore({ containerRef: outletWrapperRef, key: activeTaskId })

  return (
    <div
      data-testid="workspace-shell"
      // `h-full`: the height of the app's content area, whatever the header
      // above it measures. A calc on a guessed header height drifts with it.
      className="flex h-full min-h-0 overflow-hidden"
    >
      <div
        data-testid="workspace-sidebar-column"
        className="hidden h-full w-64 shrink-0 overflow-hidden lg:block"
      >
        <WorkspaceSidebar />
      </div>

      <main className="flex h-full min-w-0 flex-1 flex-col overflow-hidden">
        {/* TileBar renders null when no tabs are open, so the column
            collapses down to the Outlet content. */}
        <TileBar />
        <div ref={outletWrapperRef} className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden">
          <Outlet />
        </div>
      </main>

      {/* Command palette — globally mounted for every /workspace/* route.
          Hidden until Cmd+K / Ctrl+K. Self-contained; owns focus, esc, nav. */}
      <CommandPalette open={palette.open} onOpenChange={palette.setOpen} />

      {/* Quick-open — scoped to currently-open task tabs. Cmd+P / Ctrl+P. */}
      <QuickOpenPalette open={quickOpen.open} onOpenChange={quickOpen.setOpen} />
    </div>
  )
}


export default WorkspaceLayout
