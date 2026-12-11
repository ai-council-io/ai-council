import { describe, it, expect } from 'vitest'
import { AxiosError } from 'axios'
import { isReauthRequiredError, reauthProvider, reauthMessage } from './forge-errors'

function reauth409(provider = 'gitlab', message = 'reconnect please'): AxiosError {
  const err = new AxiosError('Request failed with status code 409')
  // Minimal shape isReauthRequiredError reads — status + structured detail.
  err.response = {
    status: 409,
    statusText: 'Conflict',
    headers: {},
    config: {} as never,
    data: { detail: { error_code: 'forge_reauth_required', provider, message } },
  }
  return err
}

describe('forge-errors', () => {
  it('detects a 409 forge_reauth_required error', () => {
    const err = reauth409()
    expect(isReauthRequiredError(err)).toBe(true)
    expect(reauthProvider(err)).toBe('gitlab')
    expect(reauthMessage(err)).toBe('reconnect please')
  })

  it('ignores a 409 that is not a reauth error', () => {
    const err = new AxiosError('conflict')
    err.response = {
      status: 409,
      statusText: 'Conflict',
      headers: {},
      config: {} as never,
      data: { detail: 'some other conflict' },
    }
    expect(isReauthRequiredError(err)).toBe(false)
  })

  it('ignores non-409 statuses', () => {
    const err = new AxiosError('server error')
    err.response = {
      status: 500,
      statusText: 'Server Error',
      headers: {},
      config: {} as never,
      data: { detail: { error_code: 'forge_reauth_required', provider: 'gitlab' } },
    }
    expect(isReauthRequiredError(err)).toBe(false)
  })

  it('ignores non-axios errors and falls back on message', () => {
    expect(isReauthRequiredError(new Error('boom'))).toBe(false)
    expect(reauthProvider(new Error('boom'))).toBeNull()
    expect(reauthMessage(new Error('boom'))).toMatch(/reconnect/i)
  })
})
