import { act, renderHook } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { isCmdPEvent, useCmdP } from './use-cmd-p'


describe('isCmdPEvent', () => {
  it('accepts Cmd+P', () => {
    expect(isCmdPEvent(new KeyboardEvent('keydown', { key: 'p', metaKey: true }))).toBe(true)
  })

  it('accepts Ctrl+P', () => {
    expect(isCmdPEvent(new KeyboardEvent('keydown', { key: 'p', ctrlKey: true }))).toBe(true)
  })

  it('accepts shifted P', () => {
    expect(isCmdPEvent(new KeyboardEvent('keydown', { key: 'P', metaKey: true }))).toBe(true)
  })

  it('rejects plain p', () => {
    expect(isCmdPEvent(new KeyboardEvent('keydown', { key: 'p' }))).toBe(false)
  })

  it('rejects Cmd+Q', () => {
    expect(isCmdPEvent(new KeyboardEvent('keydown', { key: 'q', metaKey: true }))).toBe(false)
  })
})


describe('useCmdP', () => {
  it('starts closed', () => {
    const { result } = renderHook(() => useCmdP())
    expect(result.current.open).toBe(false)
  })

  it('Cmd+P opens the panel', () => {
    const { result } = renderHook(() => useCmdP())
    act(() => {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'p', metaKey: true }))
    })
    expect(result.current.open).toBe(true)
  })

  it('Cmd+P again closes it', () => {
    const { result } = renderHook(() => useCmdP())
    act(() => {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'p', metaKey: true }))
    })
    act(() => {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'p', metaKey: true }))
    })
    expect(result.current.open).toBe(false)
  })

  it('toggle and setOpen work', () => {
    const { result } = renderHook(() => useCmdP())
    act(() => {
      result.current.toggle()
    })
    expect(result.current.open).toBe(true)
    act(() => {
      result.current.setOpen(false)
    })
    expect(result.current.open).toBe(false)
  })

  it('ignores other keystrokes', () => {
    const { result } = renderHook(() => useCmdP())
    act(() => {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'a', metaKey: true }))
    })
    expect(result.current.open).toBe(false)
  })
})
