import { beforeEach, describe, expect, it } from 'vitest'
import { useWorkspaceStore } from './workspace-store'


// ---------------------------------------------------------------------------
// Each test starts from a clean slate — no persistence means `getState()`
// survives across tests inside the same Vitest worker.
// ---------------------------------------------------------------------------

beforeEach(() => {
  useWorkspaceStore.getState().resetTabs()
})


describe('workspace-store — initial state', () => {
  it('starts with an empty openTaskIds list', () => {
    expect(useWorkspaceStore.getState().openTaskIds).toEqual([])
  })
})


describe('workspace-store — openTaskTab', () => {
  it('appends a new id', () => {
    useWorkspaceStore.getState().openTaskTab('a')
    expect(useWorkspaceStore.getState().openTaskIds).toEqual(['a'])
  })

  it('appends distinct ids in call order', () => {
    useWorkspaceStore.getState().openTaskTab('a')
    useWorkspaceStore.getState().openTaskTab('b')
    useWorkspaceStore.getState().openTaskTab('c')
    expect(useWorkspaceStore.getState().openTaskIds).toEqual(['a', 'b', 'c'])
  })

  it('is idempotent — re-opening an already-open id does not duplicate', () => {
    useWorkspaceStore.getState().openTaskTab('a')
    useWorkspaceStore.getState().openTaskTab('b')
    useWorkspaceStore.getState().openTaskTab('a')
    expect(useWorkspaceStore.getState().openTaskIds).toEqual(['a', 'b'])
  })

  it('ignores blank ids', () => {
    useWorkspaceStore.getState().openTaskTab('')
    expect(useWorkspaceStore.getState().openTaskIds).toEqual([])
  })
})


describe('workspace-store — closeTaskTab', () => {
  it('removes the id', () => {
    useWorkspaceStore.getState().openTaskTab('a')
    useWorkspaceStore.getState().openTaskTab('b')
    useWorkspaceStore.getState().closeTaskTab('a')
    expect(useWorkspaceStore.getState().openTaskIds).toEqual(['b'])
  })

  it('is a no-op for ids that are not open', () => {
    useWorkspaceStore.getState().openTaskTab('a')
    useWorkspaceStore.getState().closeTaskTab('nonexistent')
    expect(useWorkspaceStore.getState().openTaskIds).toEqual(['a'])
  })

  it('preserves relative order of remaining ids', () => {
    for (const id of ['a', 'b', 'c', 'd']) {
      useWorkspaceStore.getState().openTaskTab(id)
    }
    useWorkspaceStore.getState().closeTaskTab('b')
    expect(useWorkspaceStore.getState().openTaskIds).toEqual(['a', 'c', 'd'])
  })

  it('drops per-task UI state alongside the tab', () => {
    useWorkspaceStore.getState().openTaskTab('a')
    useWorkspaceStore.getState().setTaskMode('a', 'files')
    useWorkspaceStore.getState().setTaskInfoOpen('a', true)
    useWorkspaceStore.getState().setTaskFocusMode('a', true)
    useWorkspaceStore.getState().setScrollForTask('a', 200)
    useWorkspaceStore.getState().closeTaskTab('a')
    expect(useWorkspaceStore.getState().taskModeByTaskId).toEqual({})
    expect(useWorkspaceStore.getState().taskInfoOpenByTaskId).toEqual({})
    expect(useWorkspaceStore.getState().taskFocusModeByTaskId).toEqual({})
    expect(useWorkspaceStore.getState().scrollPositionsByTaskId).toEqual({})
  })
})


describe('workspace-store — reorderTaskTabs', () => {
  beforeEach(() => {
    for (const id of ['a', 'b', 'c', 'd']) {
      useWorkspaceStore.getState().openTaskTab(id)
    }
  })

  it('moves an id from a higher index to a lower one', () => {
    useWorkspaceStore.getState().reorderTaskTabs(2, 0)
    expect(useWorkspaceStore.getState().openTaskIds).toEqual(['c', 'a', 'b', 'd'])
  })

  it('moves an id from a lower index to a higher one', () => {
    useWorkspaceStore.getState().reorderTaskTabs(1, 3)
    expect(useWorkspaceStore.getState().openTaskIds).toEqual(['a', 'c', 'd', 'b'])
  })

  it('is a no-op when from === to', () => {
    useWorkspaceStore.getState().reorderTaskTabs(1, 1)
    expect(useWorkspaceStore.getState().openTaskIds).toEqual(['a', 'b', 'c', 'd'])
  })

  it('clamps out-of-range indices (does not throw)', () => {
    useWorkspaceStore.getState().reorderTaskTabs(10, -5)
    expect(useWorkspaceStore.getState().openTaskIds).toHaveLength(4)
  })
})


describe('workspace-store — resetTabs', () => {
  it('clears openTaskIds', () => {
    useWorkspaceStore.getState().openTaskTab('a')
    useWorkspaceStore.getState().openTaskTab('b')
    useWorkspaceStore.getState().resetTabs()
    expect(useWorkspaceStore.getState().openTaskIds).toEqual([])
  })

  it('clears all per-task UI maps', () => {
    useWorkspaceStore.getState().openTaskTab('a')
    useWorkspaceStore.getState().setTaskMode('a', 'files')
    useWorkspaceStore.getState().setTaskInfoOpen('a', true)
    useWorkspaceStore.getState().setTaskFocusMode('a', true)
    useWorkspaceStore.getState().setScrollForTask('a', 100)
    useWorkspaceStore.getState().resetTabs()
    expect(useWorkspaceStore.getState().taskModeByTaskId).toEqual({})
    expect(useWorkspaceStore.getState().taskInfoOpenByTaskId).toEqual({})
    expect(useWorkspaceStore.getState().taskFocusModeByTaskId).toEqual({})
    expect(useWorkspaceStore.getState().scrollPositionsByTaskId).toEqual({})
  })
})


describe('workspace-store — no right panel', () => {
  // The workspace had a right-hand panel reserved for conventions and
  // knowledge that never received content; it was removed together with
  // its open/closed state. A field nothing renders is state nobody can see.
  it('carries no right-panel state', () => {
    const state = useWorkspaceStore.getState() as unknown as Record<string, unknown>
    expect('rightPanelOpen' in state).toBe(false)
    expect('toggleRightPanel' in state).toBe(false)
    expect('setRightPanelOpen' in state).toBe(false)
  })
})


describe('workspace-store — taskMode', () => {
  it('defaults to chat for unseen tasks', () => {
    expect(useWorkspaceStore.getState().getTaskMode('unseen')).toBe('chat')
  })

  it('setTaskMode persists chat / files', () => {
    useWorkspaceStore.getState().setTaskMode('a', 'files')
    expect(useWorkspaceStore.getState().getTaskMode('a')).toBe('files')
    useWorkspaceStore.getState().setTaskMode('a', 'chat')
    expect(useWorkspaceStore.getState().getTaskMode('a')).toBe('chat')
  })

  it('persists devserver and quality modes (T11.6)', () => {
    useWorkspaceStore.getState().setTaskMode('a', 'devserver')
    expect(useWorkspaceStore.getState().getTaskMode('a')).toBe('devserver')
    useWorkspaceStore.getState().setTaskMode('a', 'quality')
    expect(useWorkspaceStore.getState().getTaskMode('a')).toBe('quality')
  })

  it('rejects invalid mode value', () => {
    useWorkspaceStore.getState().setTaskMode('a', 'bogus' as 'chat')
    expect(useWorkspaceStore.getState().taskModeByTaskId).toEqual({})
  })

  it('rejects blank taskId', () => {
    useWorkspaceStore.getState().setTaskMode('', 'files')
    expect(useWorkspaceStore.getState().taskModeByTaskId).toEqual({})
  })

  it('is idempotent — no state churn when value unchanged', () => {
    useWorkspaceStore.getState().setTaskMode('a', 'files')
    const snapshot = useWorkspaceStore.getState().taskModeByTaskId
    useWorkspaceStore.getState().setTaskMode('a', 'files')
    expect(useWorkspaceStore.getState().taskModeByTaskId).toBe(snapshot)
  })
})


describe('workspace-store — taskInfoOpen', () => {
  it('defaults to false (collapsed) for unseen tasks', () => {
    expect(useWorkspaceStore.getState().getTaskInfoOpen('unseen')).toBe(false)
  })

  it('setTaskInfoOpen persists value', () => {
    useWorkspaceStore.getState().setTaskInfoOpen('a', true)
    expect(useWorkspaceStore.getState().getTaskInfoOpen('a')).toBe(true)
    useWorkspaceStore.getState().setTaskInfoOpen('a', false)
    expect(useWorkspaceStore.getState().getTaskInfoOpen('a')).toBe(false)
  })

  it('rejects non-boolean value', () => {
    useWorkspaceStore
      .getState()
      .setTaskInfoOpen('a', 'yes' as unknown as boolean)
    expect(useWorkspaceStore.getState().taskInfoOpenByTaskId).toEqual({})
  })

  it('rejects blank taskId', () => {
    useWorkspaceStore.getState().setTaskInfoOpen('', true)
    expect(useWorkspaceStore.getState().taskInfoOpenByTaskId).toEqual({})
  })

  it('is idempotent', () => {
    useWorkspaceStore.getState().setTaskInfoOpen('a', true)
    const snapshot = useWorkspaceStore.getState().taskInfoOpenByTaskId
    useWorkspaceStore.getState().setTaskInfoOpen('a', true)
    expect(useWorkspaceStore.getState().taskInfoOpenByTaskId).toBe(snapshot)
  })
})


describe('workspace-store — taskFocusMode', () => {
  it('defaults to false for unseen tasks', () => {
    expect(useWorkspaceStore.getState().getTaskFocusMode('unseen')).toBe(false)
  })

  it('setTaskFocusMode persists value', () => {
    useWorkspaceStore.getState().setTaskFocusMode('a', true)
    expect(useWorkspaceStore.getState().getTaskFocusMode('a')).toBe(true)
    useWorkspaceStore.getState().setTaskFocusMode('a', false)
    expect(useWorkspaceStore.getState().getTaskFocusMode('a')).toBe(false)
  })

  it('rejects non-boolean value', () => {
    useWorkspaceStore
      .getState()
      .setTaskFocusMode('a', 1 as unknown as boolean)
    expect(useWorkspaceStore.getState().taskFocusModeByTaskId).toEqual({})
  })

  it('rejects blank taskId', () => {
    useWorkspaceStore.getState().setTaskFocusMode('', true)
    expect(useWorkspaceStore.getState().taskFocusModeByTaskId).toEqual({})
  })

  it('is idempotent', () => {
    useWorkspaceStore.getState().setTaskFocusMode('a', true)
    const snapshot = useWorkspaceStore.getState().taskFocusModeByTaskId
    useWorkspaceStore.getState().setTaskFocusMode('a', true)
    expect(useWorkspaceStore.getState().taskFocusModeByTaskId).toBe(snapshot)
  })
})


describe('workspace-store — scroll positions', () => {
  it('starts with empty scroll map', () => {
    expect(useWorkspaceStore.getState().scrollPositionsByTaskId).toEqual({})
  })

  it('setScrollForTask persists the value', () => {
    useWorkspaceStore.getState().setScrollForTask('tid-a', 320)
    expect(useWorkspaceStore.getState().scrollPositionsByTaskId).toEqual({
      'tid-a': 320,
    })
  })

  it('setScrollForTask updates existing value', () => {
    useWorkspaceStore.getState().setScrollForTask('tid-a', 320)
    useWorkspaceStore.getState().setScrollForTask('tid-a', 480)
    expect(useWorkspaceStore.getState().scrollPositionsByTaskId['tid-a']).toBe(480)
  })

  it('setScrollForTask ignores blank taskId', () => {
    useWorkspaceStore.getState().setScrollForTask('', 100)
    expect(useWorkspaceStore.getState().scrollPositionsByTaskId).toEqual({})
  })

  it('setScrollForTask ignores negative y', () => {
    useWorkspaceStore.getState().setScrollForTask('tid-a', -5)
    expect(useWorkspaceStore.getState().scrollPositionsByTaskId).toEqual({})
  })

  it('setScrollForTask ignores NaN y', () => {
    useWorkspaceStore.getState().setScrollForTask('tid-a', Number.NaN)
    expect(useWorkspaceStore.getState().scrollPositionsByTaskId).toEqual({})
  })

  it('setScrollForTask ignores Infinity y', () => {
    useWorkspaceStore.getState().setScrollForTask('tid-a', Number.POSITIVE_INFINITY)
    expect(useWorkspaceStore.getState().scrollPositionsByTaskId).toEqual({})
  })

  it('no-op when value unchanged (no state churn)', () => {
    useWorkspaceStore.getState().setScrollForTask('tid-a', 200)
    const snapshot = useWorkspaceStore.getState().scrollPositionsByTaskId
    useWorkspaceStore.getState().setScrollForTask('tid-a', 200)
    expect(useWorkspaceStore.getState().scrollPositionsByTaskId).toBe(snapshot)
  })

  it('getScrollForTask returns value or undefined', () => {
    useWorkspaceStore.getState().setScrollForTask('tid-a', 200)
    expect(useWorkspaceStore.getState().getScrollForTask('tid-a')).toBe(200)
    expect(useWorkspaceStore.getState().getScrollForTask('tid-missing')).toBeUndefined()
  })
})
