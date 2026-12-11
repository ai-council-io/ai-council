import { beforeEach, describe, expect, it } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import {
  chatDraftKey,
  DRAFT_STORAGE_KEY,
  taskDraftKey,
  useDraft,
  useDraftStore,
} from './draft-store'

beforeEach(() => {
  useDraftStore.getState().reset()
  localStorage.clear()
})

describe('draft keys', () => {
  it('gives every conversation its own key, and the unstarted chat a slot', () => {
    expect(chatDraftKey('conv-a')).not.toBe(chatDraftKey('conv-b'))
    expect(chatDraftKey(undefined)).toBe('chat:new')
    expect(taskDraftKey('task-1')).not.toBe(chatDraftKey('task-1'))
  })
})

describe('useDraft', () => {
  it('keeps drafts of different keys apart', () => {
    const a = renderHook(() => useDraft<string>('chat:a'))
    const b = renderHook(() => useDraft<string>('chat:b'))

    act(() => a.result.current.setText('hello from A'))

    expect(a.result.current.text).toBe('hello from A')
    expect(b.result.current.text).toBe('')
  })

  it('swaps the draft when the key changes and restores it on the way back', () => {
    const { result, rerender } = renderHook(
      ({ key }: { key: string }) => useDraft<string>(key),
      { initialProps: { key: 'chat:a' } },
    )

    act(() => result.current.setText('half-written question'))
    rerender({ key: 'chat:b' })

    expect(result.current.text).toBe('')

    act(() => result.current.setText('other chat'))
    rerender({ key: 'chat:a' })

    expect(result.current.text).toBe('half-written question')
  })

  it('composes successive attachment updates within one tick', () => {
    const { result } = renderHook(() => useDraft<string>('task:1'))

    act(() => {
      result.current.setAttachments((prev) => [...prev, 'first'])
      result.current.setAttachments((prev) => [...prev, 'second'])
    })

    expect(result.current.attachments).toEqual(['first', 'second'])
  })

  it('clear drops text and attachments for that key only', () => {
    const a = renderHook(() => useDraft<string>('chat:a'))
    const b = renderHook(() => useDraft<string>('chat:b'))

    act(() => {
      a.result.current.setText('a text')
      a.result.current.setAttachments(['a file'])
      b.result.current.setText('b text')
    })
    act(() => a.result.current.clear())

    expect(a.result.current.text).toBe('')
    expect(a.result.current.attachments).toEqual([])
    expect(b.result.current.text).toBe('b text')
  })

  it('reset wipes every draft (logout on a shared browser)', () => {
    const { result } = renderHook(() => useDraft<string>('chat:a'))

    act(() => result.current.setText('private half-written message'))
    act(() => useDraftStore.getState().reset())

    expect(result.current.text).toBe('')
    expect(useDraftStore.getState().draftsByKey).toEqual({})
  })
})


describe('drafts survive the tab', () => {
  // A half-written message is the only state in this app the user authored and
  // the server has never seen. Losing a send used to lose the text with it,
  // because the compose buffer lived in memory alone.
  it('writes the text to localStorage under a stable key', () => {
    const { result } = renderHook(() => useDraft<string>(taskDraftKey('task-1')))
    act(() => result.current.setText('survives a reload'))

    const raw = localStorage.getItem(DRAFT_STORAGE_KEY)
    expect(raw).toBeTruthy()
    expect(JSON.parse(raw!).state.draftsByKey['task:task-1'].text)
      .toBe('survives a reload')
  })

  it('does not persist attachments — their upload state and paths go stale', () => {
    const { result } = renderHook(() => useDraft<string>(taskDraftKey('task-2')))
    act(() => {
      result.current.setText('with a file')
      result.current.setAttachments(['/abs/uploaded.png'])
    })

    const stored = JSON.parse(localStorage.getItem(DRAFT_STORAGE_KEY)!)
    expect(stored.state.draftsByKey['task:task-2'])
      .toEqual({ text: 'with a file', attachments: [] })
  })

  it('drops the key from storage once the draft is empty', () => {
    const { result } = renderHook(() => useDraft<string>(taskDraftKey('task-3')))
    act(() => result.current.setText('typed'))
    act(() => result.current.setText(''))

    const stored = JSON.parse(localStorage.getItem(DRAFT_STORAGE_KEY)!)
    expect(stored.state.draftsByKey['task:task-3']).toBeUndefined()
  })

  it('clearStorage wipes the persisted copy (shared browser, logout)', () => {
    const { result } = renderHook(() => useDraft<string>(taskDraftKey('task-4')))
    act(() => result.current.setText('private'))
    act(() => {
      useDraftStore.getState().reset()
      useDraftStore.persist.clearStorage()
    })

    expect(localStorage.getItem(DRAFT_STORAGE_KEY)).toBeNull()
  })
})
