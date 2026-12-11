import { useCallback, useSyncExternalStore } from 'react'

const TOKEN_KEY = 'ai-council-token'
const USER_KEY = 'ai-council-user'

export interface UserInfo {
  name: string
  email: string
  role: string
  draft_mode?: boolean
}

const listeners = new Set<() => void>()

function subscribe(callback: () => void) {
  listeners.add(callback)

  // Cross-tab sync: a sibling tab wrote/cleared the token or user blob.
  const onStorage = (e: StorageEvent) => {
    if (e.key === TOKEN_KEY || e.key === USER_KEY || e.key === null) {
      callback()
    }
  }
  // Same-tab sync: lib/auth-refresh writes localStorage directly (without
  // going through `setToken`), so it dispatches this CustomEvent to nudge
  // every `useAuth` subscriber to re-snapshot.
  const onTokenUpdate = () => callback()

  window.addEventListener('storage', onStorage)
  window.addEventListener('ai-council-token-updated', onTokenUpdate)
  return () => {
    listeners.delete(callback)
    window.removeEventListener('storage', onStorage)
    window.removeEventListener('ai-council-token-updated', onTokenUpdate)
  }
}

function getUser(): UserInfo | null {
  const raw = localStorage.getItem(USER_KEY)
  if (!raw) return null
  try {
    return JSON.parse(raw) as UserInfo
  } catch {
    return null
  }
}

function notifyListeners() {
  listeners.forEach((l) => l())
}

// Snapshot function for useSyncExternalStore — returns a stable object
// when the underlying data hasn't changed (referential equality).
let cachedSnapshot: { token: string | null; user: UserInfo | null } | null = null
let lastTokenRaw: string | null | undefined
let lastUserRaw: string | null | undefined

function getSnapshot() {
  const tokenRaw = localStorage.getItem(TOKEN_KEY)
  const userRaw = localStorage.getItem(USER_KEY)
  if (cachedSnapshot && tokenRaw === lastTokenRaw && userRaw === lastUserRaw) {
    return cachedSnapshot
  }
  lastTokenRaw = tokenRaw
  lastUserRaw = userRaw
  cachedSnapshot = { token: tokenRaw, user: getUser() }
  return cachedSnapshot
}

function getServerSnapshot() {
  return { token: null, user: null }
}

export function useAuth() {
  const snapshot = useSyncExternalStore(subscribe, getSnapshot, getServerSnapshot)

  const setToken = useCallback((value: string, user?: UserInfo) => {
    localStorage.setItem(TOKEN_KEY, value)
    if (user) {
      localStorage.setItem(USER_KEY, JSON.stringify(user))
    }
    notifyListeners()
  }, [])

  // NOTE: there is intentionally no client-only "clearToken" here. Logging
  // out MUST revoke the server-side refresh-token family + cookies, otherwise
  // the next `/auth/refresh` silently re-mints a session. The single canonical
  // logout lives in `lib/logout.ts` (`logoutAndClearState`); use that.

  return {
    token: snapshot.token,
    isAuthenticated: !!snapshot.token,
    user: snapshot.user,
    isAdmin: snapshot.user?.role === 'admin',
    draftMode: snapshot.user?.draft_mode ?? false,
    setToken,
  }
}
