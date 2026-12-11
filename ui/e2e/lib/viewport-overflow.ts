import type { Page } from '@playwright/test'

/**
 * Is anything on screen drawn where nobody can reach it?
 *
 * WHAT THIS DOES NOT DO, stated first because the gaps decide how much a green
 * result is worth:
 *
 *  - It opens nothing. Coverage is exactly the states the CALLER drives it
 *    into, which is why every caller asserts the state it wanted is on screen
 *    before measuring. A probe run against a page whose panel never opened is
 *    green for the wrong reason.
 *  - It flags only what lies ENTIRELY outside its clipping box. Partial
 *    overflow is ordinary — truncated text, a decorative bleed, a shadow — and
 *    flagging it would drown the real finding. The measured defect was total:
 *    a 320px panel at left=1916 in a 1916px window.
 *  - It ignores an element inside a horizontally SCROLLABLE ancestor. The
 *    project deliberately allows `overflow-x: auto` for wide tables and code,
 *    and a reader can scroll to that content. Only a `hidden`/`clip` ancestor
 *    makes it unreachable, and unreachable is the defect.
 *  - It judges the horizontal axis only. Pages scroll vertically by design.
 *
 * The check itself: for every rendered element, walk up to the nearest ancestor
 * that constrains it horizontally (falling back to the document), and report it
 * when that ancestor CLIPS and the element sits wholly beyond the clip box. A
 * flagged element whose parent is also flagged is dropped, so one stranded
 * panel reports once instead of once per descendant.
 *
 * `examined` travels with the result on purpose. Zero offenders out of zero
 * examined is not a clean bill; it means the page had not rendered.
 */
export interface OverflowFinding {
  element: string
  clipper: string
  left: number
  right: number
  clipLeft: number
  clipRight: number
}

export interface OverflowReport {
  examined: number
  offenders: OverflowFinding[]
}

export async function measureViewportOverflow(page: Page): Promise<OverflowReport> {
  return page.evaluate(() => {
    const describe = (el: Element): string => {
      const id = el.id ? `#${el.id}` : ''
      const testid = el.getAttribute('data-testid')
      const cls =
        typeof el.className === 'string' && el.className.trim()
          ? '.' + el.className.trim().split(/\s+/).slice(0, 3).join('.')
          : ''
      return `${el.tagName.toLowerCase()}${id}${testid ? `[data-testid=${testid}]` : ''}${cls}`
    }

    const clipsHorizontally = (overflowX: string) => overflowX === 'hidden' || overflowX === 'clip'

    const rootStyle = getComputedStyle(document.documentElement)
    const bodyStyle = getComputedStyle(document.body)
    const rootClips =
      clipsHorizontally(rootStyle.overflowX) || clipsHorizontally(bodyStyle.overflowX)

    const flagged = new Set<Element>()
    const offenders: OverflowFinding[] = []
    let examined = 0

    for (const el of Array.from(document.body.querySelectorAll('*'))) {
      const style = getComputedStyle(el)
      if (style.display === 'none' || style.visibility === 'hidden') continue
      if (Number.parseFloat(style.opacity) === 0) continue

      const rect = el.getBoundingClientRect()
      if (rect.width < 1 || rect.height < 1) continue
      examined++

      let clipper: Element | null = el.parentElement
      let clipperStyle: CSSStyleDeclaration | null = null
      while (clipper) {
        const s = getComputedStyle(clipper)
        if (s.overflowX !== 'visible') {
          clipperStyle = s
          break
        }
        clipper = clipper.parentElement
      }

      let clipLeft: number
      let clipRight: number
      let clipperName: string
      let clips: boolean
      if (clipper && clipperStyle) {
        const cr = clipper.getBoundingClientRect()
        clipLeft = cr.left + clipper.clientLeft
        clipRight = clipLeft + clipper.clientWidth
        clipperName = describe(clipper)
        clips = clipsHorizontally(clipperStyle.overflowX)
      } else {
        clipLeft = 0
        clipRight = document.documentElement.clientWidth
        clipperName = ':root'
        clips = rootClips
      }
      if (!clips) continue

      const whollyOutside = rect.left >= clipRight - 1 || rect.right <= clipLeft + 1
      if (!whollyOutside) continue
      if (el.parentElement && flagged.has(el.parentElement)) {
        flagged.add(el)
        continue
      }
      flagged.add(el)
      offenders.push({
        element: describe(el),
        clipper: clipperName,
        left: Math.round(rect.left),
        right: Math.round(rect.right),
        clipLeft: Math.round(clipLeft),
        clipRight: Math.round(clipRight),
      })
    }

    return { examined, offenders }
  })
}

export function describeReport(report: OverflowReport): string {
  const head = `examined ${report.examined} rendered elements, ${report.offenders.length} drawn out of reach`
  if (report.offenders.length === 0) return head
  const rows = report.offenders.map(
    (o) =>
      `  ${o.element}  at [${o.left}, ${o.right}]  clipped by ${o.clipper} [${o.clipLeft}, ${o.clipRight}]`,
  )
  return [head, ...rows].join('\n')
}
