import { afterEach, describe, expect, it, vi } from 'vitest'

import { filenameFromDisposition, saveBlob } from './download'

describe('filenameFromDisposition', () => {
  it('prefers the extended form, which carries the name in any alphabet', () => {
    // What api_gateway.content_disposition builds: both forms, always.
    const header =
      "attachment; filename=\"ai-council-knowledge-download.json\"; " +
      "filename*=UTF-8''ai-council-knowledge-%D0%BF%D1%80%D0%BE%D0%B5%D0%BA%D1%82.json"
    expect(filenameFromDisposition(header, 'x.json')).toBe('ai-council-knowledge-проект.json')
  })

  it('reads the plain form when the extended one is absent', () => {
    expect(filenameFromDisposition('attachment; filename="bundle.json"', 'x.json')).toBe(
      'bundle.json',
    )
  })

  it('falls back when the header says nothing usable', () => {
    expect(filenameFromDisposition(undefined, 'fallback.json')).toBe('fallback.json')
    expect(filenameFromDisposition('attachment', 'fallback.json')).toBe('fallback.json')
    // A malformed escape must not throw out of a download.
    expect(filenameFromDisposition("attachment; filename*=UTF-8''%E0%A4%A", 'f.json')).toBe(
      'f.json',
    )
  })
})

describe('saveBlob', () => {
  const originalCreate = URL.createObjectURL
  const originalRevoke = URL.revokeObjectURL

  afterEach(() => {
    URL.createObjectURL = originalCreate
    URL.revokeObjectURL = originalRevoke
    vi.useRealTimers()
  })

  it('clicks before it revokes, and revokes on the next task (Safari)', () => {
    vi.useFakeTimers()
    const order: string[] = []
    URL.createObjectURL = vi.fn(() => {
      order.push('create')
      return 'blob:mock'
    })
    URL.revokeObjectURL = vi.fn(() => {
      order.push('revoke')
    })
    const click = vi
      .spyOn(HTMLAnchorElement.prototype, 'click')
      .mockImplementation(() => order.push('click'))

    saveBlob(new Blob(['{}']), 'archive.json')
    expect(order).toEqual(['create', 'click'])
    vi.runAllTimers()
    expect(order).toEqual(['create', 'click', 'revoke'])
    expect(document.querySelector('a[download]')).toBeNull()
    click.mockRestore()
  })
})
