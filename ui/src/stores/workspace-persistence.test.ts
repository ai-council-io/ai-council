import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useWorkspaceStore } from './workspace-store'
import {
  hydrateWorkspaceStore,
  installAutoSave,
  type WorkspacePersistedShape,
  type WorkspaceStorage,
} from './workspace-persistence'


// ---------------------------------------------------------------------------
// Fake storage — explicit over fake-indexeddb so this suite stays fast and
// synchronous in test-scheduling terms.
// ---------------------------------------------------------------------------


function makeFakeStorage(
  initial: Partial<WorkspacePersistedShape> | null = null,
): WorkspaceStorage & { writes: WorkspacePersistedShape[] } {
  let saved: WorkspacePersistedShape | null = initial as WorkspacePersistedShape | null
  const writes: WorkspacePersistedShape[] = []
  return {
    writes,
    get: async () => saved,
    set: async (state) => {
      saved = state
      writes.push(state)
    },
  }
}


function makeThrowingStorage(): WorkspaceStorage {
  return {
    get: async () => {
      throw new Error('get blew up')
    },
    set: async () => {
      throw new Error('set blew up')
    },
  }
}


beforeEach(() => {
  useWorkspaceStore.getState().resetTabs()
})


// ---------------------------------------------------------------------------
// hydrate
// ---------------------------------------------------------------------------


describe('hydrateWorkspaceStore', () => {
  it('applies persisted openTaskIds to the store', async () => {
    const storage = makeFakeStorage({
      openTaskIds: ['a', 'b', 'c'],
    })
    await hydrateWorkspaceStore(useWorkspaceStore, storage)
    expect(useWorkspaceStore.getState().openTaskIds).toEqual(['a', 'b', 'c'])
  })

  it('still loads a record written while the right panel existed', async () => {
    // Every browser that opened the workspace before the panel was removed
    // holds a v5 record carrying `rightPanelOpen`. It must load as before,
    // and the retired field must not come back into the store.
    const storage = makeFakeStorage({
      openTaskIds: ['a'],
      // @ts-expect-error — field of the retired right panel, absent from the v6 shape
      rightPanelOpen: true,
      taskModeByTaskId: { a: 'files' },
    })
    await hydrateWorkspaceStore(useWorkspaceStore, storage)
    const state = useWorkspaceStore.getState() as unknown as Record<string, unknown>
    expect(useWorkspaceStore.getState().openTaskIds).toEqual(['a'])
    expect(useWorkspaceStore.getState().taskModeByTaskId).toEqual({ a: 'files' })
    expect('rightPanelOpen' in state).toBe(false)
  })

  it('is a no-op when storage returns null', async () => {
    const storage = makeFakeStorage(null)
    useWorkspaceStore.getState().openTaskTab('in-memory')
    await hydrateWorkspaceStore(useWorkspaceStore, storage)
    expect(useWorkspaceStore.getState().openTaskIds).toEqual(['in-memory'])
  })

  it('swallows storage errors silently (workspace must not lock up)', async () => {
    const storage = makeThrowingStorage()
    await expect(
      hydrateWorkspaceStore(useWorkspaceStore, storage),
    ).resolves.toBeUndefined()
  })

  it('defensively coerces malformed openTaskIds to []', async () => {
    const storage = makeFakeStorage({
      // @ts-expect-error — intentionally wrong shape to simulate corrupt DB
      openTaskIds: 'not-an-array',
    })
    await hydrateWorkspaceStore(useWorkspaceStore, storage)
    expect(useWorkspaceStore.getState().openTaskIds).toEqual([])
  })

  it('coerces taskMode map — keeps every work mode, drops unknown values', async () => {
    // The task page has four work modes. The coercion once knew only the
    // first two, so a task left on Dev server or Quality reopened on Chat
    // after every reload.
    const storage = makeFakeStorage({
      // @ts-expect-error — bogus value
      taskModeByTaskId: { a: 'chat', b: 'files', c: 'bogus', d: 'devserver', e: 'quality' },
    })
    await hydrateWorkspaceStore(useWorkspaceStore, storage)
    expect(useWorkspaceStore.getState().taskModeByTaskId).toEqual({
      a: 'chat',
      b: 'files',
      d: 'devserver',
      e: 'quality',
    })
  })

  it('does NOT hydrate taskInfoOpen map — collapsed on every page load', async () => {
    // UX rule: task-info row always starts collapsed on a fresh page
    // load.  Old persisted records may still carry the field; the
    // hydrate path drops it on the floor and the auto-save
    // overwrites it on the next visibility-hidden event.
    const storage = makeFakeStorage({
      // @ts-expect-error — legacy v4 field, not on the v5 shape
      taskInfoOpenByTaskId: { a: true, b: false },
    })
    await hydrateWorkspaceStore(useWorkspaceStore, storage)
    expect(useWorkspaceStore.getState().taskInfoOpenByTaskId).toEqual({})
  })

  it('coerces taskFocusMode map — drops non-booleans', async () => {
    const storage = makeFakeStorage({
      // @ts-expect-error — bogus value
      taskFocusModeByTaskId: { a: true, b: 1 },
    })
    await hydrateWorkspaceStore(useWorkspaceStore, storage)
    expect(useWorkspaceStore.getState().taskFocusModeByTaskId).toEqual({
      a: true,
    })
  })

  it('handles legacy records missing the new per-task UI maps', async () => {
    const storage = makeFakeStorage({
      openTaskIds: ['a'],
      // taskMode/info/focus maps absent — pre-v4 record
    })
    await hydrateWorkspaceStore(useWorkspaceStore, storage)
    expect(useWorkspaceStore.getState().taskModeByTaskId).toEqual({})
    expect(useWorkspaceStore.getState().taskInfoOpenByTaskId).toEqual({})
    expect(useWorkspaceStore.getState().taskFocusModeByTaskId).toEqual({})
  })
})


// ---------------------------------------------------------------------------
// installAutoSave
// ---------------------------------------------------------------------------


describe('installAutoSave', () => {
  function fireVisibilityHidden() {
    Object.defineProperty(document, 'visibilityState', {
      configurable: true,
      get: () => 'hidden',
    })
    document.dispatchEvent(new Event('visibilitychange'))
  }

  function fireVisibilityVisible() {
    Object.defineProperty(document, 'visibilityState', {
      configurable: true,
      get: () => 'visible',
    })
    document.dispatchEvent(new Event('visibilitychange'))
  }

  function firePagehide() {
    window.dispatchEvent(new Event('pagehide'))
  }

  it('saves current store state when tab becomes hidden', async () => {
    const storage = makeFakeStorage()
    const onWrite = vi.fn()
    const cleanup = installAutoSave(useWorkspaceStore, storage, { onWrite })
    useWorkspaceStore.getState().openTaskTab('x')
    useWorkspaceStore.getState().setTaskMode('x', 'files')
    useWorkspaceStore.getState().setTaskInfoOpen('x', true)
    useWorkspaceStore.getState().setTaskFocusMode('x', false)
    fireVisibilityHidden()
    await new Promise((r) => setTimeout(r, 0))
    expect(onWrite).toHaveBeenCalledTimes(1)
    expect(onWrite).toHaveBeenCalledWith({
      openTaskIds: ['x'],
      scrollPositionsByTaskId: {},
      taskModeByTaskId: { x: 'files' },
      // taskInfoOpenByTaskId omitted — not persisted in v5+.
      taskFocusModeByTaskId: { x: false },
    })
    cleanup()
  })

  it('does NOT save on visibility back to visible', async () => {
    const storage = makeFakeStorage()
    const onWrite = vi.fn()
    const cleanup = installAutoSave(useWorkspaceStore, storage, { onWrite })
    useWorkspaceStore.getState().openTaskTab('x')
    fireVisibilityVisible()
    await new Promise((r) => setTimeout(r, 0))
    expect(onWrite).not.toHaveBeenCalled()
    cleanup()
  })

  it('saves on pagehide regardless of visibilityState', async () => {
    const storage = makeFakeStorage()
    const onWrite = vi.fn()
    const cleanup = installAutoSave(useWorkspaceStore, storage, { onWrite })
    useWorkspaceStore.getState().openTaskTab('y')
    firePagehide()
    await new Promise((r) => setTimeout(r, 0))
    expect(onWrite).toHaveBeenCalledTimes(1)
    cleanup()
  })

  it('cleanup removes both listeners', async () => {
    const storage = makeFakeStorage()
    const onWrite = vi.fn()
    const cleanup = installAutoSave(useWorkspaceStore, storage, { onWrite })
    cleanup()
    fireVisibilityHidden()
    firePagehide()
    await new Promise((r) => setTimeout(r, 0))
    expect(onWrite).not.toHaveBeenCalled()
  })

  it('survives storage errors without throwing', async () => {
    const storage = makeThrowingStorage()
    const onWrite = vi.fn()
    const cleanup = installAutoSave(useWorkspaceStore, storage, { onWrite })
    fireVisibilityHidden()
    await expect(
      new Promise((r) => setTimeout(r, 0)),
    ).resolves.toBeUndefined()
    expect(onWrite).not.toHaveBeenCalled()
    cleanup()
  })
})
