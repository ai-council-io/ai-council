import { describe, expect, it } from 'vitest'
import { createdToast } from './write-receipt'

describe('createdToast', () => {
  it('says a failed link instead of presenting the kept links as the new patterns’ answer', () => {
    const toast = createdToast({
      fqn: 'p::knowledge/note/x',
      linked_count: 0,
      link_error: 'TransientError: DeadlockDetected',
    })

    expect(toast.kind).toBe('warning')
    expect(toast.message).toContain('linking it to code failed')
    expect(toast.message).toContain('DeadlockDetected')
  })

  it('stays a plain success when the links were written', () => {
    const toast = createdToast({ fqn: 'p::knowledge/note/x', linked_count: 3, link_error: '' })

    expect(toast).toEqual({ kind: 'success', message: 'Knowledge entry created. Linked to 3 entities.' })
  })

  it('reads a receipt from a server that predates the field as a success', () => {
    expect(createdToast({ fqn: 'p::knowledge/note/x', linked_count: 2 }).kind).toBe('success')
  })
})
