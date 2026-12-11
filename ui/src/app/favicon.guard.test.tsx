import { describe, expect, it } from 'vitest'
import { existsSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { render } from '@testing-library/react'
import { Brain } from 'lucide-react'
import { Logo } from '@/components/common/Logo'

// The browser tab shows the product's mark: the lucide BrainCircuit that Logo draws beside the
// name, and that the user manual's cover and the video intro reuse. The favicon is a static file
// in public/ — the browser fetches it before any script runs — so it cannot import the icon and
// carries a copy of its shapes. This holds the copy to what Logo actually renders: a lucide
// upgrade that redraws the icon, or Logo switching to another icon, turns it red.
//
// What this does not see: the colours (the index.css primary tokens, written into the file by
// hand) and browsers that take no SVG icon — there is no raster fallback.

const UI_ROOT = join(__dirname, '..', '..')
const SHAPES = 'path, circle, ellipse, line, polyline, polygon, rect'
const STROKE_ATTRIBUTES = ['viewBox', 'fill', 'stroke-width', 'stroke-linecap', 'stroke-linejoin']

function shapes(svg: Element): string[] {
  return Array.from(svg.querySelectorAll(SHAPES)).map((shape) =>
    [shape.tagName.toLowerCase(), ...Array.from(shape.attributes, (a) => `${a.name}=${a.value}`).sort()].join(' '),
  )
}

function strokeOf(svg: Element): Record<string, string | null> {
  return Object.fromEntries(STROKE_ATTRIBUTES.map((name) => [name, svg.getAttribute(name)]))
}

function renderedIcon(ui: React.ReactElement): Element {
  const svg = render(ui).container.querySelector('svg')
  if (!svg) throw new Error('the component rendered no <svg>')
  return svg
}

function faviconPath(): string {
  const html = readFileSync(join(UI_ROOT, 'index.html'), 'utf-8')
  const href = new DOMParser().parseFromString(html, 'text/html').querySelector('link[rel="icon"]')?.getAttribute('href')
  if (!href) throw new Error('index.html declares no <link rel="icon">')
  return join(UI_ROOT, 'public', href)
}

function favicon(): { svg: Element; text: string } {
  const text = readFileSync(faviconPath(), 'utf-8')
  const svg = new DOMParser().parseFromString(text, 'image/svg+xml').documentElement
  return { svg, text }
}

describe('the browser tab shows the product logo', () => {
  it('the instrument tells one icon from another (control)', () => {
    const logo = shapes(renderedIcon(<Logo collapsed />))
    expect(logo.length).toBeGreaterThan(0)
    expect(shapes(renderedIcon(<Brain />))).not.toEqual(logo)
  })

  it('index.html points at a file that ships in public/', () => {
    expect(existsSync(faviconPath()), faviconPath()).toBe(true)
  })

  it('the favicon draws the shapes Logo draws, with the same stroke', () => {
    const logo = renderedIcon(<Logo collapsed />)
    const { svg } = favicon()
    expect(svg.tagName).toBe('svg')
    expect(shapes(svg)).toEqual(shapes(logo))
    expect(strokeOf(svg)).toEqual(strokeOf(logo))
  })

  it('the favicon stays visible on a dark tab strip', () => {
    expect(favicon().text).toMatch(/@media\s*\(prefers-color-scheme:\s*dark\)/)
  })
})
