import { expect, type ElementHandle, type Locator, type Page, type TestInfo } from '@playwright/test'

export async function record(testInfo: TestInfo, name: string, value: unknown) {
  await testInfo.attach(`${name}.json`, {
    body: JSON.stringify(value, null, 2),
    contentType: 'application/json',
  })
}

export async function measureColumns(page: Page) {
  return page.evaluate(() => {
    const box = (el: Element) => el.getBoundingClientRect().toJSON() as DOMRect
    const card = (selector: string) => {
      const el = document.querySelector(selector)?.closest('.bg-card')
      if (!el) throw new Error(`Card missing for ${selector}`)
      return box(el)
    }

    const headerElement = document.querySelector<HTMLElement>('[data-testid=knowledge-header]')!
    const header = box(headerElement)
    const heading = (name: string) => Array.from(document.querySelectorAll('h4'))
      .find(el => el.textContent?.trim() === name)
    const historicalReport = heading('Requirements')?.closest<HTMLElement>('.bg-card')
    const report = headerElement.querySelector('[data-testid=knowledge-requirements-report]')
      ?? headerElement.querySelector('[data-testid=knowledge-requirements-toggle]') ?? historicalReport
    if (!report) throw new Error('Requirements missing from tools')
    const requirements = box(report)
    const list = document.querySelector('[data-testid=knowledge-list]')!
    const summaryCard = heading('Most-read knowledge')?.closest('.bg-card')
    const summary = summaryCard ? box(summaryCard) : null
    const summaryInList = Boolean(summaryCard && list.contains(summaryCard))
    const row = card('[data-testid=knowledge-list] h3')
    const detail = card('[data-testid=knowledge-detail] h2')
    const main = document.querySelector('main')!
    const toolsEnd = historicalReport ? Math.min(header.bottom, requirements.bottom) : header.bottom
    const toolsStyle = getComputedStyle(headerElement)
    const toolsLeft = historicalReport ? requirements.left : header.left + parseFloat(toolsStyle.paddingLeft)
    const toolsRight = historicalReport ? requirements.right : header.right - parseFloat(toolsStyle.paddingRight)
    return {
      header, requirements, summary, summaryInList, row, detail,
      topGaps: [((summaryInList && summary) || row).top - toolsEnd, detail.top - toolsEnd],
      columnGap: detail.left - row.right,
      summaryEdgeOffsets: summary && [summary.left - row.left, summary.right - row.right],
      headerEdgeOffsets: [row.left - toolsLeft, detail.right - toolsRight],
      headerScrollbars: (historicalReport ? [headerElement, historicalReport.parentElement!] : [])
        .map(el => el.offsetWidth - el.clientWidth),
      pageInsets: [row.left - box(main).left, box(main).right - detail.right],
    }
  })
}

export async function horizontalOverflow(target: Locator) {
  return target.evaluate(el => el.scrollWidth - el.clientWidth)
}

export function expectDistance(actual: number, expected: number, label: string) {
  expect.soft(Math.abs(actual - expected), `${label}: ${actual}px, expected ${expected}px`).toBeLessThanOrEqual(1)
}

// Intersect the actual client boxes on each clipping axis. A child scrollport
// can report nonzero clientHeight while an ancestor clips the whole thing.
export async function visibleBox(target: Locator | ElementHandle<HTMLElement>, outset = 0) {
  const measure = (el: Element, outset: number) => {
    const rect = el.getBoundingClientRect()
    const left = rect.left - outset, top = rect.top - outset
    const right = rect.right + outset, bottom = rect.bottom + outset
    let clipLeft = 0, clipTop = 0, clipRight = innerWidth, clipBottom = innerHeight
    for (let parent = el.parentElement; parent; parent = parent.parentElement) {
      const style = getComputedStyle(parent)
      const box = parent.getBoundingClientRect()
      const x = box.left + parent.clientLeft, y = box.top + parent.clientTop
      if (style.overflowX !== 'visible') {
        clipLeft = Math.max(clipLeft, x)
        clipRight = Math.min(clipRight, x + parent.clientWidth)
      }
      if (style.overflowY !== 'visible') {
        clipTop = Math.max(clipTop, y)
        clipBottom = Math.min(clipBottom, y + parent.clientHeight)
      }
    }
    return {
      left, top, right, bottom, clipLeft, clipTop, clipRight, clipBottom,
      width: right - left, height: bottom - top,
      visibleWidth: Math.max(0, Math.min(clipRight, right) - Math.max(clipLeft, left)),
      visibleHeight: Math.max(0, Math.min(clipBottom, bottom) - Math.max(clipTop, top)),
    }
  }
  if ('asElement' in target) return target.evaluate(measure, outset)
  return target.evaluate(measure, outset)
}

export async function readingScrollport(paragraph: Locator) {
  return paragraph.evaluateHandle(el => {
    for (let parent = el.parentElement; parent; parent = parent.parentElement) {
      if (getComputedStyle(parent).overflowY === 'auto' && parent.scrollHeight > parent.clientHeight) {
        return parent
      }
    }
    throw new Error('Article has no vertical scrollport')
  })
}

export async function pageScroll(page: Page) {
  return page.evaluate(() => {
    const list = document.querySelector('[data-testid=knowledge-list]')
    const viewport = list?.querySelector('[data-radix-scroll-area-viewport]') ?? list
    return { list: viewport?.scrollTop, main: document.querySelector('main')?.scrollTop, window: scrollY }
  })
}
