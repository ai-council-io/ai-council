import { describe, it, expect, beforeEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { useAuth } from './use-auth'

const TOKEN_KEY = 'ai-council-token'
const USER_KEY = 'ai-council-user'

describe('useAuth', () => {
  beforeEach(() => {
    localStorage.clear()
  })

  it('returns unauthenticated when no token', () => {
    const { result } = renderHook(() => useAuth())

    expect(result.current.token).toBeNull()
    expect(result.current.isAuthenticated).toBe(false)
    expect(result.current.user).toBeNull()
  })

  it('returns authenticated when token exists', () => {
    localStorage.setItem(TOKEN_KEY, 'test-token')
    const { result } = renderHook(() => useAuth())

    expect(result.current.token).toBe('test-token')
    expect(result.current.isAuthenticated).toBe(true)
  })

  it('setToken saves token and user info', () => {
    const { result } = renderHook(() => useAuth())

    act(() => {
      result.current.setToken('new-token', { name: 'Alice', email: 'alice@example.com', role: 'user' })
    })

    expect(result.current.token).toBe('new-token')
    expect(result.current.isAuthenticated).toBe(true)
    expect(result.current.user).toEqual({ name: 'Alice', email: 'alice@example.com', role: 'user' })
    expect(localStorage.getItem(TOKEN_KEY)).toBe('new-token')
    expect(JSON.parse(localStorage.getItem(USER_KEY)!)).toEqual({ name: 'Alice', email: 'alice@example.com', role: 'user' })
  })

  it('setToken works without user info for backwards compatibility', () => {
    const { result } = renderHook(() => useAuth())

    act(() => {
      result.current.setToken('bare-token')
    })

    expect(result.current.token).toBe('bare-token')
    expect(result.current.isAuthenticated).toBe(true)
    expect(result.current.user).toBeNull()
  })

  it('returns stored user info', () => {
    localStorage.setItem(TOKEN_KEY, 'test-token')
    localStorage.setItem(USER_KEY, JSON.stringify({ name: 'Bob', email: 'bob@test.com' }))
    const { result } = renderHook(() => useAuth())

    expect(result.current.user).toEqual({ name: 'Bob', email: 'bob@test.com' })
  })

  // Logging out is intentionally NOT a client-only method on this hook — it
  // must revoke the server session too, so it lives in `lib/logout.ts`
  // (`logoutAndClearState`). See that module's tests for logout coverage.

  it('multiple hooks stay in sync', () => {
    const { result: hook1 } = renderHook(() => useAuth())
    const { result: hook2 } = renderHook(() => useAuth())

    act(() => {
      hook1.current.setToken('shared-token', { name: 'Shared', email: 'shared@test.com', role: 'admin' })
    })

    expect(hook2.current.token).toBe('shared-token')
    expect(hook2.current.isAuthenticated).toBe(true)
    expect(hook2.current.user).toEqual({ name: 'Shared', email: 'shared@test.com', role: 'admin' })
  })

  it('returns null user when stored JSON is invalid', () => {
    localStorage.setItem(TOKEN_KEY, 'test-token')
    localStorage.setItem(USER_KEY, 'not-valid-json')
    const { result } = renderHook(() => useAuth())

    expect(result.current.user).toBeNull()
  })
})
