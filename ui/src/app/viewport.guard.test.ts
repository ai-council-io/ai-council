import { describe, expect, it } from 'vitest'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join, relative } from 'node:path'

// Two properties of the page frame a phone depends on, held where a browser emulator cannot hold
// them (measured 2026-10-21):
//
// 1. `100vh` (`h-screen`) is the LARGE viewport on iOS Safari — taller than what is visible while
//    the toolbar shows. A frame of that height lets the document scroll, and the scroll carries the
//    header up under the status bar and the Dynamic Island, where a tap belongs to iOS. Headless
//    Chromium and WebKit draw no toolbar, so there `100vh` equals the screen and nothing shows it.
//    A frame is `dvh` — the height actually visible.
// 2. Without `viewport-fit=cover` Safari reports every `env(safe-area-inset-*)` as 0, so the
//    insets the frame pads itself with would never arrive.
//
// What this does not see: a height written in a style object, a CSS file other than the ones under
// src/, or `vh` in a number other than 100.

const UI_ROOT = join(__dirname, '..', '..')
const SRC = join(UI_ROOT, 'src')
const FULL_SCREEN = /\b(?:min-|max-)?h-screen\b|\b100vh\b/

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name)
    if (statSync(path).isDirectory()) return sources(path)
    return /\.(tsx?|css)$/.test(name) && !/\.test\.tsx?$/.test(name) ? [path] : []
  })
}

function fullScreenLines(text: string): string[] {
  return text.split('\n').filter((line) => FULL_SCREEN.test(line))
}

describe('the page frame fits what a phone shows', () => {
  it('the instrument sees a full-screen height (control)', () => {
    expect(fullScreenLines('<div className="flex h-screen">')).toHaveLength(1)
    expect(fullScreenLines('  height: 100vh;')).toHaveLength(1)
    expect(fullScreenLines('<div className="flex h-dvh min-h-dvh">')).toEqual([])
  })

  it('reads the real source tree', () => {
    expect(sources(SRC).length).toBeGreaterThan(200)
  })

  it('no frame is as tall as the large viewport', () => {
    const offenders = sources(SRC).flatMap((file) =>
      fullScreenLines(readFileSync(file, 'utf-8')).map((line) => `${relative(UI_ROOT, file)}: ${line.trim()}`),
    )
    expect(offenders, 'use h-dvh / min-h-dvh: 100vh is taller than the visible area on iOS').toEqual([])
  })

  it('the viewport lets the page read the safe-area insets', () => {
    const html = readFileSync(join(UI_ROOT, 'index.html'), 'utf-8')
    const viewport = html.match(/<meta\s+name="viewport"\s+content="([^"]*)"/)?.[1] ?? ''
    expect(viewport).toContain('width=device-width')
    expect(viewport).toContain('viewport-fit=cover')
  })
})
