/**
 * The texts of an entry the selected branch sees (ADR-233, BR-4.7b), listed beside it in the branch's own order —
 * `line_texts` as graph-service hands it over with the read by address.
 *
 * What turns these red: the list drawn for an entry with one text or none; the branch's order lost; the text the
 * branch reads not said, or opened by its own address instead of the entry's; the open text offered as a link to
 * itself; a rival a conflict names or a deletion not marked; another text not reachable by its own path.
 */
import { render, screen, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router'
import { describe, expect, it } from 'vitest'

import { TooltipProvider } from '@/components/ui/tooltip'
import type { KnowledgeDetail } from '@/types/api'
import type { LineText } from '@/types/knowledge-revisions'
import { lineTextRows, shownText } from '../lib/revision-marks'
import { DetailPanel } from './DetailPanel'

const P = 'p1'
const ENTRY = `${P}::knowledge/note/plan`

function text(address: string, branch: string, hops: number, more: Partial<LineText> = {}): LineText {
  return {
    address, branch, hops, title: `the plan as ${branch} names it`, content_hash: `h-${address}`, tombstone: false,
    read_here: false, ...more,
  }
}

/** y edited the entry; it reads its own revision, then main's text it replaced. */
const ON_Y = [text(`${ENTRY}@2`, 'y', 0, { read_here: true }), text(`${ENTRY}@head`, 'main', 1)]

function detail(more: Partial<KnowledgeDetail> = {}): KnowledgeDetail {
  return {
    fqn: ENTRY, type: 'note', title: 'The plan', content: 'BODY', format: 'markdown', tags: [],
    affected_patterns: [], created_at: null, updated_at: null, ...more,
  }
}

function renderPanel(d: KnowledgeDetail, address: string = ENTRY) {
  return render(
    <MemoryRouter initialEntries={[`/projects/${P}/knowledge/note/plan?q=x`]}>
      <TooltipProvider>
        <Routes>
          <Route
            path="/projects/:id/knowledge/:entryType?/:entryId?"
            element={
              <DetailPanel
                detail={d} isLoading={false} isDeleted={false} editing={false} isSaving={false} address={address}
                onClose={() => {}} onStartEdit={() => {}} onCancelEdit={() => {}} onSave={() => {}}
                onDelete={() => {}} onRestore={() => {}}
              />
            }
          />
        </Routes>
      </TooltipProvider>
    </MemoryRouter>,
  )
}

describe('the rows of the texts a branch sees', () => {
  it('are none for an entry without revisions or with one text', () => {
    expect(lineTextRows(detail(), { kind: 'entry' }, ENTRY)).toEqual([])
    expect(lineTextRows(detail({ line_texts: [ON_Y[1]] }), { kind: 'entry' }, ENTRY)).toEqual([])
  })

  it("keep the branch's order and name each text, its branch and whether that is one this branch was cut from", () => {
    const d = detail({ revision: `${ENTRY}@2`, line_texts: ON_Y })
    const rows = lineTextRows(d, shownText(d, ENTRY), ENTRY)
    expect(rows.map((r) => [r.label, r.branch, r.fromAncestor, r.isRead])).toEqual([
      ['revision 2', 'y', false, true],
      ["the entry's own text", 'main', true, false],
    ])
  })

  it('open the text the branch reads by the entry, any other by its own address', () => {
    const d = detail({ revision: `${ENTRY}@2`, line_texts: ON_Y })
    expect(lineTextRows(d, shownText(d, ENTRY), ENTRY).map((r) => r.opens)).toEqual([ENTRY, `${ENTRY}@head`])
  })

  it('mark the open text: the one read on the entry, the one asked for on its own address', () => {
    const onEntry = detail({ revision: `${ENTRY}@2`, line_texts: ON_Y })
    expect(lineTextRows(onEntry, shownText(onEntry, ENTRY), ENTRY).map((r) => r.isShown)).toEqual([true, false])
    const onHead = detail({ revision: `${ENTRY}@head`, line_texts: ON_Y })
    const shown = shownText(onHead, `${ENTRY}@head`)
    expect(lineTextRows(onHead, shown, ENTRY).map((r) => r.isShown)).toEqual([false, true])
  })

  it('mark the rival a conflict names and a deletion', () => {
    const d = detail({
      revision: `${ENTRY}@3`,
      revision_conflict: `${ENTRY}@head`,
      line_texts: [text(`${ENTRY}@3`, 'y', 0, { read_here: true }), text(`${ENTRY}@head`, 'main', 0),
        text(`${ENTRY}@4`, 'z', 1, { tombstone: true })],
    })
    const rows = lineTextRows(d, shownText(d, ENTRY), ENTRY)
    expect(rows.map((r) => [r.isRival, r.isDeleted])).toEqual([[false, false], [true, false], [false, true]])
  })
})

describe('the list on the panel', () => {
  it('is not drawn for an entry with one text', () => {
    renderPanel(detail({ line_texts: [ON_Y[1]] }))
    expect(screen.queryByTestId('line-texts')).toBeNull()
  })

  it("lists the texts above the body, the branch's own first, each other text reachable by its own path", () => {
    renderPanel(detail({ revision: `${ENTRY}@2`, line_texts: ON_Y }))
    const list = screen.getByTestId('line-texts')
    expect(within(list).getByText('This branch sees 2 texts of this entry')).toBeTruthy()
    const items = within(list).getAllByRole('listitem')
    expect(items.map((li) => li.textContent)).toEqual([
      expect.stringMatching(/^revision 2 \(open\) on y[^(]*read here$/),
      expect.stringMatching(/^the entry's own text on main \(a branch this one was cut from\)/),
    ])
    expect(items[0].getAttribute('aria-current')).toBe('true')
    expect(within(items[0]).queryByRole('link')).toBeNull()
    expect(within(items[1]).getByRole('link', { name: "the entry's own text" }).getAttribute('href'))
      .toBe(`/projects/${P}/knowledge/note/plan@head?q=x`)
    const body = screen.getByText('BODY')
    expect(list.compareDocumentPosition(body) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })
})
