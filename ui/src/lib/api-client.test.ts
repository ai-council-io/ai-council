/**
 * The server's sentence reaches the caller, once, for every caller (audit AF-141).
 *
 * `ExplainPanel` printed `mutation.error.message` — axios's "Request failed with
 * status code 503" — while the gateway had put WHICH dependency was unavailable
 * in the response body. The class is wider than one panel: `extractApiError` has
 * existed for exactly this and is used by 31 call sites, while 10 others read
 * `error.message` straight. `api-errors.guard.test.ts` catches one spelling of
 * the mistake (`x instanceof Error ? x.message`); a bare `mutation.error.message`
 * is not that spelling, so the guard never saw these.
 *
 * Converting the ten would have left the eleventh to remember. The rewrite lives
 * in the one response interceptor every request already passes through, so a
 * site that never heard of the helper is correct anyway.
 *
 * These tests drive the REAL `apiClient` through a fake transport rather than
 * re-implementing the interceptor beside it. A test that replays the mechanism
 * cannot fail when the mechanism is deleted — which is the whole point of having
 * one.
 */
import type { AxiosAdapter } from 'axios'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { extractApiError } from './api-errors'
import { apiClient } from './api-client'

const realAdapter = apiClient.defaults.adapter

beforeEach(() => {
  // A token that is not expired, so the REQUEST interceptor's
  // `getValidAccessToken` takes its fast path. Without it every request here
  // waits on a refresh attempt that has nowhere to go — measured at ~3s per
  // request, ~25s for this file, which is how a correct test file gets deleted
  // for being slow.
  const header = btoa(JSON.stringify({ alg: 'none', typ: 'JWT' }))
  const payload = btoa(JSON.stringify({ exp: Math.floor(Date.now() / 1000) + 3600 }))
  localStorage.setItem('ai-council-token', `${header}.${payload}.`)
})

afterEach(() => {
  apiClient.defaults.adapter = realAdapter
  localStorage.clear()
})

/** A transport that always answers with this status and body. */
function respondWith(status: number, data: unknown): void {
  const adapter: AxiosAdapter = async (config) =>
    Promise.reject(
      Object.assign(new Error(`Request failed with status code ${status}`), {
        isAxiosError: true,
        config,
        response: { status, statusText: '', data, headers: {}, config },
        toJSON: () => ({}),
      }),
    )
  apiClient.defaults.adapter = adapter
}

async function failedRequest(): Promise<Error> {
  try {
    await apiClient.get('/anything')
  } catch (err) {
    return err as Error
  }
  throw new Error('the request was expected to fail')
}

describe('the response interceptor carries the server’s words', () => {
  it('lifts a plain string detail onto the message', async () => {
    respondWith(404, { detail: 'no entity with that FQN in this project' })
    expect((await failedRequest()).message).toBe(
      'no entity with that FQN in this project',
    )
  })

  it('survives the 502/503 retry path, which is where ExplainPanel lives', async () => {
    // 503 is the status that panel actually shows, and the interceptor RETRIES it twice
    // with 1s + 2s backoff before giving up — so the message has to still be right on the
    // error that finally escapes, not merely on the first one.
    //
    // Those three seconds are a deliberate WAIT, not a slow render: measured at 3 008 ms
    // idle and 3 014 ms under 2x CPU oversubscription, i.e. the machine's load does not
    // touch it. This test used to carry its own 15 000 ms limit because the inherited
    // ceiling was 5 000 ms; that ceiling is now 20 000 ms, measured, in vite.config.ts, so
    // the override would only make THIS test — the one that legitimately waits longest —
    // the tightest-bounded one in the suite.
    respondWith(503, { detail: 'graph-service is unavailable' })
    expect((await failedRequest()).message).toBe('graph-service is unavailable')
  })

  it('lifts the message out of a structured detail', async () => {
    respondWith(400, { detail: { error: 'bad_branch', message: 'branch main is protected' } })
    expect((await failedRequest()).message).toBe('branch main is protected')
  })

  it('leaves axios’s own message when the server explained nothing', async () => {
    // The control. Without it, a rewrite to `undefined` or `''` passes both tests
    // above and silently blanks every error the server does not explain.
    respondWith(500, {})
    expect((await failedRequest()).message).toBe('Request failed with status code 500')
  })

  it('repeats a read that met a 502, and never a write', async () => {
    // The repeat exists for a gateway that is restarting. A 502 or 503 does not prove the call
    // never ran — until 2026-09-22 the gateway itself answered 502 for a server fault AFTER the
    // call had run — so repeating a POST could make it land twice. Reads are repeated; writes
    // are left to the person, whose text stays where they typed it.
    const calls: string[] = []
    const failing: AxiosAdapter = async (config) => {
      calls.push(String(config.method).toUpperCase())
      return Promise.reject(
        Object.assign(new Error('Request failed with status code 502'), {
          isAxiosError: true,
          config,
          response: { status: 502, statusText: '', data: {}, headers: {}, config },
          toJSON: () => ({}),
        }),
      )
    }
    apiClient.defaults.adapter = failing
    await apiClient.post('/write', { a: 1 }).catch(() => undefined)
    await apiClient.delete('/write/1').catch(() => undefined)
    expect(calls).toEqual(['POST', 'DELETE'])

    calls.length = 0
    await apiClient.get('/read').catch(() => undefined)
    expect(calls).toEqual(['GET', 'GET', 'GET'])
  })

  it('does not consume response.data.detail, which 31 sites read directly', async () => {
    respondWith(404, { detail: 'graph-service is unavailable' })
    const err = await failedRequest()
    const body = (err as { response?: { data?: { detail?: string } } }).response?.data
    expect(body?.detail).toBe('graph-service is unavailable')
    expect(extractApiError(err)).toBe('graph-service is unavailable')
  })
})
