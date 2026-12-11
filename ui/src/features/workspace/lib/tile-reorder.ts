import { useWorkspaceStore } from '@/stores/workspace-store'

// Reorder on dnd-kit DragEnd. Kept out of TileBar.tsx so that file exports
// only components (Fast Refresh).

export function reorderOnDragEnd(activeId: string, overId: string) {
  if (activeId === overId) return
  const state = useWorkspaceStore.getState()
  const from = state.openTaskIds.indexOf(activeId)
  const to = state.openTaskIds.indexOf(overId)
  if (from < 0 || to < 0) return
  state.reorderTaskTabs(from, to)
}
