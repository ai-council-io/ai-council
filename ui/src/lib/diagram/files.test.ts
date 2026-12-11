import { afterEach, describe, expect, it, vi } from 'vitest'
import { copyText, diagramFileName, svgFileContent } from './files'

describe('diagramFileName', () => {
  it.each([
    [undefined, 'diagram.svg'],
    ['', 'diagram.svg'],
    ['Потеря сессии: два хранилища', 'потеря-сессии-два-хранилища.svg'],
    ['ADR-171: review/overlay (prune)!', 'adr-171-review-overlay-prune.svg'],
    ['  ---  ', 'diagram.svg'],
  ])('names %j as %s', (title, name) => {
    expect(diagramFileName(title)).toBe(name)
  })

  it('keeps a long title to a usable length without a trailing dash', () => {
    const name = diagramFileName('a'.repeat(59) + ' b c d e f')
    expect(name.length).toBeLessThanOrEqual(64)
    expect(name).not.toMatch(/-\.svg$/)
  })
})

describe('svgFileContent', () => {
  it('gives the file its own size and an XML prolog, so it opens right outside the page', () => {
    const file = svgFileContent({
      svg: '<svg id="mmd-render-1" width="100%" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 180"></svg>',
      id: 'mmd-render-1',
      width: 320,
      height: 180,
      layout: 'elk',
    })
    expect(file.startsWith('<?xml version="1.0" encoding="UTF-8"?>\n<svg')).toBe(true)
    expect(file).toContain('width="320" height="180"')
    expect(file).not.toContain('width="100%"')
  })
})

describe('copyText', () => {
  afterEach(() => {
    Reflect.deleteProperty(navigator, 'clipboard')
  })

  it('reports success only when the browser took the text', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    await expect(copyText('graph TD')).resolves.toBe(true)
    expect(writeText).toHaveBeenCalledWith('graph TD')
  })

  it('reports failure when the page may not use the clipboard, or the browser refuses', async () => {
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true })
    await expect(copyText('graph TD')).resolves.toBe(false)

    vi.spyOn(console, 'warn').mockImplementation(() => {})
    const writeText = vi.fn().mockRejectedValue(new DOMException('Document is not focused', 'NotAllowedError'))
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    await expect(copyText('graph TD')).resolves.toBe(false)
  })
})
