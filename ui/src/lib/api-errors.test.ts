import { describe, expect, it } from 'vitest'
import { AxiosError, AxiosHeaders } from 'axios'
import { extractApiError } from './api-errors'

function axiosErrorWith(data: unknown, status = 409): AxiosError {
  const err = new AxiosError('Request failed with status code ' + status)
  err.response = {
    data,
    status,
    statusText: '',
    headers: new AxiosHeaders(),
    config: { headers: new AxiosHeaders() },
  }
  return err
}

describe('extractApiError', () => {
  it('returns a plain string detail', () => {
    const err = axiosErrorWith({
      detail:
        "Repository https://gl.example.com/odoo/northwind.git is already connected to project 'odoo/northwind' (a4000000).",
    })
    expect(extractApiError(err)).toContain("project 'odoo/northwind'")
  })

  it('unwraps the structured detail api-gateway sends for rejected writes', () => {
    const err = axiosErrorWith({ detail: { error: 'conflict', message: 'Already connected' } })
    expect(extractApiError(err)).toBe('Already connected')
  })

  it('prefers the caller fallback over axios boilerplate when the server sent no detail', () => {
    // "Request failed with status code 500" restates the status the UI is
    // already reacting to; the caller's description of the operation is the
    // only thing here that tells the user WHAT failed.
    const err = axiosErrorWith({}, 500)
    expect(extractApiError(err, 'Could not create project')).toBe('Could not create project')
  })

  it('keeps the message of a non-axios Error', () => {
    expect(extractApiError(new Error('Boom'), 'fallback')).toBe('Boom')
  })

  it('falls back for a thrown non-Error', () => {
    expect(extractApiError('nope', 'fallback')).toBe('fallback')
  })
})
