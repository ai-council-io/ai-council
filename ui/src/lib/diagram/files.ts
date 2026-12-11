/**
 * Taking a diagram out of the page: its source to the clipboard, its drawing to a file.
 *
 * What it does not do: PNG. mermaid writes labels as HTML inside `foreignObject`, and a canvas
 * that draws such an SVG is marked tainted, so it can no longer be read back as an image. The
 * SVG file opens in any browser; a desktop editor may show it without those labels.
 */
import type { RenderedDiagram } from './engine'

/** A file name from a title: its letters and digits in any script, joined by dashes. */
export function diagramFileName(title?: string): string {
  const slug = (title ?? '')
    .normalize('NFKC')
    .toLowerCase()
    .replaceAll(/[^\p{L}\p{N}]+/gu, '-')
    .replace(/^-+/, '')
    .slice(0, 60)
    .replace(/-+$/, '')
  return `${slug || 'diagram'}.svg`
}

/** The drawing as a standalone SVG document, sized as drawn rather than to the page's column. */
export function svgFileContent(drawing: RenderedDiagram): string {
  const sized = drawing.svg.replace(
    /(<svg\b[^>]*?)\swidth="100%"/,
    `$1 width="${drawing.width}" height="${drawing.height}"`,
  )
  return `<?xml version="1.0" encoding="UTF-8"?>\n${sized}`
}

export function downloadSvg(drawing: RenderedDiagram, title?: string): void {
  const url = URL.createObjectURL(new Blob([svgFileContent(drawing)], { type: 'image/svg+xml' }))
  const link = document.createElement('a')
  link.href = url
  link.download = diagramFileName(title)
  document.body.append(link)
  link.click()
  link.remove()
  // The browser has taken the download over by the next task, so the URL can go then.
  setTimeout(() => URL.revokeObjectURL(url), 0)
}

/**
 * Put text on the clipboard; `true` only when the browser took it. The clipboard API exists
 * only on secure origins (https, localhost), so an install served over plain http gets `false`
 * rather than an exception, and the caller says so.
 */
export async function copyText(text: string): Promise<boolean> {
  if (!navigator.clipboard) return false
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch (err) {
    console.warn('Copying to the clipboard failed', err)
    return false
  }
}
