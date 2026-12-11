import { describe, expect, it } from 'vitest'
import { AxiosError, type AxiosResponse, type InternalAxiosRequestConfig } from 'axios'
import { defaultQueryOptions, retryWhileTheAnswerCanChange } from './query-client'

function answered(status: number): AxiosError {
  const response = {
    status,
    statusText: '',
    headers: {},
    config: { headers: {} } as InternalAxiosRequestConfig,
    data: {},
  } as AxiosResponse
  return new AxiosError(`Request failed with status code ${status}`, 'ERR_BAD_REQUEST', undefined, undefined, response)
}

describe('the app-wide retry policy', () => {
  it('is the policy every query runs under', () => {
    expect(defaultQueryOptions.queries?.retry).toBe(retryWhileTheAnswerCanChange)
  })

  // The server's considered answer about THIS request: asking again returns the same answer, and
  // the retries only hold a spinner over it (~7 s with the default backoff). Six queries had
  // switched the global retry off one by one for exactly this reason before it was fixed here.
  it.each([400, 401, 403, 404, 409, 410, 422])('does not repeat a %i', (status) => {
    expect(retryWhileTheAnswerCanChange(0, answered(status))).toBe(false)
  })

  // Answers that can change on the next ask: the server failed, timed out, or said "later".
  it.each([408, 429, 500, 502, 503, 504])('repeats a %i, three times at most', (status) => {
    expect(retryWhileTheAnswerCanChange(0, answered(status))).toBe(true)
    expect(retryWhileTheAnswerCanChange(2, answered(status))).toBe(true)
    expect(retryWhileTheAnswerCanChange(3, answered(status))).toBe(false)
  })

  it('repeats a request that never got an answer at all', () => {
    const offline = new AxiosError('Network Error', 'ERR_NETWORK')
    expect(retryWhileTheAnswerCanChange(0, offline)).toBe(true)
    expect(retryWhileTheAnswerCanChange(0, new Error('thrown by a queryFn'))).toBe(true)
  })
})
