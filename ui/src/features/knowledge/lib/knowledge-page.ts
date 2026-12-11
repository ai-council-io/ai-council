// What the Knowledge page decides and says: where its panes stand, how much of the base the
// listing shows, and what a person is told after an action. ./use-knowledge-page.ts holds the
// state and the calls; components/KnowledgePage*.tsx draw what these return.

import { toast } from 'sonner'
import { extractApiError } from '@/lib/api-errors'
import type { KnowledgeDeleteResult } from '../api/use-knowledge'
import type {
  KnowledgeFix,
  KnowledgeListResponse,
  KnowledgeRevalidateResponse,
} from '@/types/api'

/** Module-level so an absent listing yields a stable identity, not a new object. */
export const NO_SELECTION: ReadonlySet<string> = new Set()

/** Run `work` when the browser has nothing better to do; returns the cancel. */
export function whenIdle(work: () => void): () => void {
  if (typeof window.requestIdleCallback === 'function') {
    const handle = window.requestIdleCallback(work, { timeout: 3000 })
    return () => window.cancelIdleCallback(handle)
  }
  const handle = window.setTimeout(work, 200)
  return () => window.clearTimeout(handle)
}

/**
 * Where the page's header and the list stand while an entry is open (KR-43). From `lg` the list
 * sits beside the entry under the header, as it always has. Below `lg` a phone holds one pane at a
 * time: the header and the list step aside, the entry takes the screen and carries its own way back
 * (`DetailPanel`). Both are hidden by class and never unmounted — opening an entry must not redraw
 * the cards or re-read the listing (ADR-203).
 */
export function paneClasses(entryOpen: boolean): { header: string; list: string } {
  return entryOpen
    ? { header: 'hidden lg:flex', list: 'hidden shrink-0 lg:block lg:w-2/5 xl:w-[34%]' }
    : { header: '', list: 'flex-1' }
}

/**
 * The base this listing searches and how much of it the filter leaves — both counted by the
 * server over the whole filter. `base_total` is absent from a server older than ADR-203.
 */
export function listingFigures(first: KnowledgeListResponse | undefined, query: string, typeFilter: string | null) {
  const filteredTotal = first?.total ?? 0
  return {
    filteredTotal,
    baseTotal: first?.base_total ?? filteredTotal,
    showingFiltered: Boolean(query || typeFilter),
  }
}

/**
 * The page holds what has been loaded, not the whole filter: the label says which, so "all"
 * never selects less than a person believes it did.
 */
export function selectAllLabel(hasMore: boolean, loaded: number, total: number, filtered: boolean): string {
  return hasMore ? `Select all loaded (${loaded} of ${total})` : `Select all${filtered ? ' (filtered)' : ''}`
}

/** What the empty list says, and why it does not repeat advice the search note already gave. */
export function emptyListDescription(query: string, noteCount: number): string {
  // With a notice above, "try a different search term" is advice the reader has already been
  // given something better than: the server has named the words it required, where the word
  // does live, and which tag answers for it.
  if (noteCount > 0) return 'The note above says where this word does live.'
  return query
    ? 'Try a different search term.'
    : 'Knowledge entries capture architectural decisions, diagrams, and notes. Create one or use the MCP store_knowledge tool.'
}

/** A repeat delete is a no-op the server names; the toast says so rather than claim a change. */
export function announceDeleted(result: KnowledgeDeleteResult | undefined) {
  if (result?.already_deleted) toast.info('Already in the trash — nothing changed')
  else toast.success('Knowledge entry deleted')
}

/**
 * A body repaired on the way in is not what was typed; saying nothing would leave the author
 * believing their version is the one on disk.
 */
export function announceSaved(fixes: KnowledgeFix[]) {
  if (fixes.length > 0) {
    toast.success('Saved — the diagram was auto-repaired', {
      description: fixes.map((f) => f.message).join('\n'),
    })
  } else {
    toast.success('Knowledge entry updated')
  }
}

/** How long a rejection may run in a toast before it is cut at a word. */
const TOAST_REASON_CHARS = 140

/**
 * A rejection as a toast says it: its first line, cut at a word when long. The toast only points
 * at the refusal — the editor shows the server's words whole — and a long toast lies over the
 * editor's Save and Cancel, where a hovered toast never closes.
 */
export function rejectionBrief(message: string): string {
  const line = message.split('\n')[0]
  if (line.length <= TOAST_REASON_CHARS) return line
  const cut = line.lastIndexOf(' ', TOAST_REASON_CHARS)
  return `${line.slice(0, cut > 0 ? cut : TOAST_REASON_CHARS)}… — the whole reason is shown in the form.`
}

/**
 * A rejected save: a diagram that will not parse (400, which line and how to write it), or a
 * write the writer's line does not see (409, BR-1.2). The message returned is shown whole in the form.
 */
export function announceRejectedSave(err: unknown): string {
  const message = extractApiError(err)
  toast.error('Not saved — the entry was rejected', { description: rejectionBrief(message) })
  return message
}

const plural = (n: number) => (n !== 1 ? 's' : '')

/** Broken diagrams are the ones a human has to act on: loud, and named rather than counted. */
function announceBroken(broken: KnowledgeRevalidateResponse['broken']) {
  if (broken.length === 0) return
  toast.error(`${broken.length} diagram${plural(broken.length)} still will not render`, {
    description: broken.map((b) => `${b.title}: ${b.error.split('\n')[0]}`).join('\n'),
    duration: 15000,
  })
}

function announceRepaired(repaired: KnowledgeRevalidateResponse['repaired']) {
  if (repaired.length === 0) return
  toast.success(`Repaired ${repaired.length} diagram${plural(repaired.length)}`, {
    description: repaired.map((r) => `${r.title}: ${r.fixes.map((f) => f.message).join('; ')}`).join('\n'),
    duration: 10000,
  })
}

export function announceDiagramCheck(result: KnowledgeRevalidateResponse) {
  if (result.checked === 0) {
    toast.info('No diagrams to check')
    return
  }
  if (result.repaired.length === 0 && result.broken.length === 0) {
    toast.success(`All ${result.checked} diagrams render`)
    return
  }
  announceBroken(result.broken)
  announceRepaired(result.repaired)
}
