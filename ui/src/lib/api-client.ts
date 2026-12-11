import axios from 'axios'

import { serverDetail } from './api-errors'
import { getValidAccessToken, refreshAccessToken } from './auth-refresh'
import { logoutAndClearState } from './logout'

const apiClient = axios.create({
  baseURL: '/api/v1',
  headers: {
    'Content-Type': 'application/json',
  },
  withCredentials: true, // Send httpOnly cookies for refresh
})

apiClient.interceptors.request.use(async (config) => {
  // Proactively obtain a token fresh within the expiry margin (refreshing only
  // when needed, single-flight). Replaces a raw localStorage read that would
  // attach an already-expired token and rely on the 401-retry below to heal.
  const token = await getValidAccessToken()
  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})

apiClient.interceptors.response.use(
  (response) => response,
  async (error) => {
    // The server's own sentence replaces axios's boilerplate, HERE, once, for
    // every caller (audit AF-141).
    //
    // `extractApiError` has existed for this since before the audit and is used
    // by 31 call sites — and 10 others still read `error.message` straight,
    // where the gateway's "which dependency is unavailable" becomes "Request
    // failed with status code 503". Converting those ten would leave the
    // eleventh to remember, which is the shape this project's own rule forbids.
    // Rewriting the message at the single choke point makes all of them correct
    // without being touched.
    //
    // `error.response.data.detail` is NOT modified, so the 31 sites that read it
    // directly are unaffected, and `extractApiError` keeps preferring a caller's
    // fallback over axios boilerplate when the server sent no detail at all.
    const detail = serverDetail(error)
    if (detail) {
      error.message = detail
    }

    const originalRequest = error.config

    // Retry on 502/503 (API gateway restarting) — up to 2 retries with backoff, and READS
    // only. Neither status proves the call never ran: the gateway answered 502 for a server
    // fault after the call had run until 2026-09-22, and a connection dropped mid-response
    // looks the same. A repeated write can land twice, so writes are left to the person,
    // whose text stays where they typed it.
    const status = error.response?.status
    const method = (originalRequest?.method ?? 'get').toLowerCase()
    const isRead = method === 'get' || method === 'head' || method === 'options'
    if ((status === 502 || status === 503) && originalRequest && isRead) {
      const retryCount = originalRequest._retryCount ?? 0
      if (retryCount < 2) {
        originalRequest._retryCount = retryCount + 1
        await new Promise((r) => setTimeout(r, 1000 * (retryCount + 1)))
        return apiClient(originalRequest)
      }
    }

    const url = originalRequest?.url ?? ''
    const isAuthEndpoint = url.startsWith('/auth/')

    if (error.response?.status === 401 && !isAuthEndpoint && originalRequest) {
      if (!originalRequest._retry) {
        originalRequest._retry = true
        const result = await refreshAccessToken()
        if (result) {
          originalRequest.headers.Authorization = `Bearer ${result.access_token}`
          return apiClient(originalRequest)
        }
      }
      // Either the refresh chain is dead, OR the request STILL 401'd after a
      // successful refresh — the token is genuinely rejected. Force re-login
      // instead of surfacing a broken "could not load" state and letting
      // pollers (refetchInterval) hammer the 401 endpoint. The centralised
      // helper also clears chat-store / sessionStorage so the next user on a
      // shared computer doesn't inherit our state (N4).
      void logoutAndClearState()
      return Promise.reject(error)
    }

    return Promise.reject(error)
  },
)

export { apiClient }
