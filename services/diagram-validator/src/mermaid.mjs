/**
 * The parser: mermaid itself, the same version the UI draws with — that equality is
 * what makes a verdict here mean the same thing as a drawing there, and
 * tests/unit/test_mermaid_version_lockstep.py holds it.
 *
 * Only the version has to match. The UI's theme, look and layout (ui/src/lib/diagram,
 * ADR-176) decide how a diagram looks, not whether it parses, so they are not repeated
 * here; the security level is, so the two sides do not read as if they disagreed. The
 * UI's display passes (placeholders shown as text, author colours toned to the theme)
 * run on the text before drawing and are proven parse-preserving over real diagrams
 * by ui/src/lib/diagram/corpus.test.ts — so judging the STORED text here stays right.
 *
 * jsdom is not optional. Mermaid sanitises label text through DOMPurify during
 * parse; without a DOM it dies with "DOMPurify.addHook is not a function" long
 * before it reaches the grammar.
 *
 * Scope: `parse` covers the syntax class. Render-time failures are out of reach
 * here — jsdom has no layout engine — and we do not claim otherwise.
 */

import { JSDOM } from 'jsdom'

let parseFn = null

export async function getParser() {
  if (parseFn !== null) return parseFn

  const dom = new JSDOM('<!DOCTYPE html><body></body>', { pretendToBeVisual: true })
  globalThis.window = dom.window
  globalThis.document = dom.window.document

  const mermaid = (await import('mermaid')).default
  mermaid.initialize({
    startOnLoad: false,
    securityLevel: 'strict',
  })

  parseFn = async (chart) => {
    await mermaid.parse(chart)
  }
  return parseFn
}
