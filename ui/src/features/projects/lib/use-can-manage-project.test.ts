import { describe, it, expect, vi, beforeEach } from 'vitest'
import { renderHook } from '@testing-library/react'
import { useCanManageProject, useCanOnProject } from './use-can-manage-project'

let mockAuth = { isAdmin: false }
let mockUserId = ''
let mockAccessEnabled = true
let mockCan: (rt: string, feature: string, action: string, scopeId?: string) => boolean

vi.mock('@/features/auth/hooks/use-auth', () => ({
  useAuth: () => mockAuth,
}))

vi.mock('@/features/auth/hooks/use-permissions', () => ({
  usePermissions: () => ({ userId: mockUserId, accessEnabled: mockAccessEnabled, can: mockCan }),
}))

const PROJECT = { id: 'p-1', owner_id: 'user-1' }

describe('useCanManageProject', () => {
  beforeEach(() => {
    mockAuth = { isAdmin: false }
    mockUserId = 'user-1'
    mockAccessEnabled = true
    mockCan = () => false
  })

  it('allows the owner', () => {
    const { result } = renderHook(() => useCanManageProject(PROJECT))
    expect(result.current).toBe(true)
  })

  it('denies a non-owner with no grant', () => {
    const { result } = renderHook(() =>
      useCanManageProject({ id: 'p-1', owner_id: 'someone-else' }),
    )
    expect(result.current).toBe(false)
  })

  it('allows a platform admin regardless of owner', () => {
    mockAuth = { isAdmin: true }
    const { result } = renderHook(() =>
      useCanManageProject({ id: 'p-1', owner_id: 'someone-else' }),
    )
    expect(result.current).toBe(true)
  })

  // The point of the `settings` project_feature: configuration can be
  // delegated to a role without transferring ownership.
  it('allows a non-owner holding project_feature:settings:edit on this project', () => {
    mockCan = (rt, feature, action, scopeId) =>
      rt === 'project_feature' &&
      feature === 'settings' &&
      action === 'edit' &&
      scopeId === 'p-1'
    const { result } = renderHook(() =>
      useCanManageProject({ id: 'p-1', owner_id: 'someone-else' }),
    )
    expect(result.current).toBe(true)
  })

  it('does not accept a grant scoped to another project', () => {
    mockCan = (_rt, _f, _a, scopeId) => scopeId === 'p-OTHER'
    const { result } = renderHook(() =>
      useCanManageProject({ id: 'p-1', owner_id: 'someone-else' }),
    )
    expect(result.current).toBe(false)
  })

  // `view` opens the page; only `edit` unlocks the controls.
  it('does not treat a settings:view grant as manage rights', () => {
    mockCan = (_rt, _f, action) => action === 'view'
    const { result } = renderHook(() =>
      useCanManageProject({ id: 'p-1', owner_id: 'someone-else' }),
    )
    expect(result.current).toBe(false)
  })

  // Legacy rows predate ownership; the server gives them no owner bypass.
  it('denies a non-admin on an ownerless legacy project', () => {
    const { result } = renderHook(() =>
      useCanManageProject({ id: 'p-1', owner_id: null }),
    )
    expect(result.current).toBe(false)
  })

  it('denies while the permission query is still loading', () => {
    mockUserId = ''
    const { result } = renderHook(() => useCanManageProject(PROJECT))
    expect(result.current).toBe(false)
  })

  it('denies when there is no project', () => {
    const { result } = renderHook(() => useCanManageProject(undefined))
    expect(result.current).toBe(false)
  })
})

// ADR-120. The one client mirror of the server's bypass order for a project, for any feature:
// platform admin, then the project owner, then `can()` (company manager + the grant lattice).
// The two hooks above are its two oldest questions.
describe('useCanOnProject', () => {
  beforeEach(() => {
    mockAuth = { isAdmin: false }
    mockUserId = 'user-1'
    mockAccessEnabled = true
    mockCan = () => false
  })

  // The server refuses a frozen member before the owner bypass (`permission_cache.check`).
  it('refuses a frozen owner their own project', () => {
    mockAccessEnabled = false
    const { result } = renderHook(() => useCanOnProject())
    expect(result.current(PROJECT, 'chat', 'view')).toBe(false)
  })

  it('lets the owner do anything on their project, without any grant', () => {
    const { result } = renderHook(() => useCanOnProject())
    expect(result.current(PROJECT, 'chat', 'edit')).toBe(true)
    expect(result.current(PROJECT, 'code', 'edit')).toBe(true)
  })

  it('asks the lattice for exactly this project, feature and action', () => {
    const asked: string[] = []
    mockCan = (rt, feature, action, scopeId) => {
      asked.push(`${rt}:${feature}:${action}@${scopeId}`)
      return feature === 'chat' && action === 'view'
    }
    const { result } = renderHook(() => useCanOnProject())
    const project = { id: 'p-1', owner_id: 'someone-else' }
    expect(result.current(project, 'chat', 'view')).toBe(true)
    expect(result.current(project, 'chat', 'edit')).toBe(false)
    expect(asked).toEqual(['project_feature:chat:view@p-1', 'project_feature:chat:edit@p-1'])
  })

  it('answers a list of projects one by one', () => {
    mockCan = (_rt, _f, _a, scopeId) => scopeId === 'p-2'
    const { result } = renderHook(() => useCanOnProject())
    const mine = { id: 'p-1', owner_id: 'user-1' }
    const granted = { id: 'p-2', owner_id: 'someone-else' }
    const neither = { id: 'p-3', owner_id: 'someone-else' }
    expect([mine, granted, neither].map((p) => result.current(p, 'code', 'edit'))).toEqual([
      true,
      true,
      false,
    ])
  })

  it('lets a platform admin through and denies a missing project', () => {
    mockAuth = { isAdmin: true }
    const { result } = renderHook(() => useCanOnProject())
    expect(result.current({ id: 'p-1', owner_id: null }, 'review', 'edit')).toBe(true)
    mockAuth = { isAdmin: false }
    const { result: member } = renderHook(() => useCanOnProject())
    expect(member.current(undefined, 'review', 'edit')).toBe(false)
  })
})
