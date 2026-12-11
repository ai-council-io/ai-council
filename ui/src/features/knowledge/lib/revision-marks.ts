import type { KnowledgeDetail, KnowledgeItem } from '@/types/api'
import type { LineText, RevisionConflictReview } from '@/types/knowledge-revisions'

/**
 * What a person reading an entry is told about the text they got among its revisions (ADR-233) — the same
 * facts the agent is told (mcp-server `tools/revision_marks.py`), in the page's words: a link where the agent
 * gets an address to read. Read-only: a verdict of review changes no text (BR-4.6b-2b-2), and a conflict ends
 * only with an edit made from both texts — which the page's ordinary Edit is, from a branch that sees it.
 */

type Revised = Pick<KnowledgeDetail, 'revision' | 'revision_conflict' | 'revision_conflict_review'>

/** What follows an entry's address in the address of its head's text — graph-service's `HEAD_TEXT_SUFFIX`. */
const HEAD_TEXT_SUFFIX = '@head'

/** The other branch's text an entry's text conflicts with, or '' for none. */
export function conflictOf(entry: Pick<KnowledgeItem, 'revision_conflict'>): string {
  return (entry.revision_conflict ?? '').trim()
}

/** What knowledge review found about the two texts, by its relation — read from the text the line reads. */
const FOUND: Record<string, string> = {
  replaces: 'the text shown here supersedes the other one',
  replaced_by: 'the other text supersedes the one shown here — read it before relying on this one',
  disputes: 'the two texts contradict each other — neither is settled until an edit reconciles them',
  alongside: 'the two texts agree or complement each other — one text made from both would lose nothing',
}

/** Review's verdict as a sentence, or null when there is none it can name (the agent's `_review_found`). */
export function conflictReviewSaid(review: RevisionConflictReview | null | undefined): string | null {
  if (!review) return null
  const found = FOUND[review.relation]
  if (!found) return null
  const when = (review.answered_at ?? '').slice(0, 10)
  const what = (review.what ?? '').trim()
  return `Knowledge review${when ? ` (${when})` : ''} found that ${found}${what ? `: ${what}.` : '.'}`
}

/** The tail of a text's address after its entry's — `3` for `<entry>@3`, `head` for `<entry>@head`. */
export function textLabel(address: string): string {
  const at = address.lastIndexOf('@')
  return at < 0 ? address : address.slice(at + 1)
}

function withoutProject(address: string): string {
  const cut = address.indexOf('::')
  return cut < 0 ? address : address.slice(cut + 2)
}

/**
 * Which text the panel shows: one asked for by its OWN address (a branch's revision, or the head) — not
 * necessarily what any branch reads, and not something an edit is made to — or the text the reader's line
 * chose for the entry, naming the revision when it is one.
 */
export type ShownText =
  | { kind: 'own-address'; address: string; isHead: boolean }
  | { kind: 'line-revision'; address: string }
  | { kind: 'entry' }

export function shownText(entry: Revised, asked: string | undefined): ShownText {
  const revision = (entry.revision ?? '').trim()
  if (!revision) return { kind: 'entry' }
  if (asked && withoutProject(asked) === withoutProject(revision)) {
    return { kind: 'own-address', address: revision, isHead: revision.endsWith(HEAD_TEXT_SUFFIX) }
  }
  return { kind: 'line-revision', address: revision }
}

/** The listing's badge for an entry whose text conflicts with another branch's, or null. */
export function conflictBadge(entry: Pick<KnowledgeItem, 'revision_conflict'>): { label: string; title: string } | null {
  if (!conflictOf(entry)) return null
  return {
    label: 'revision conflict',
    title: 'Two branches edited this entry from the same text, and both reached this branch: it shows the later one.',
  }
}

/** One row of the list of an entry's texts the selected branch sees (BR-4.7b). */
export interface LineTextRow {
  key: string
  /** Where the row's link goes: the entry for the text the branch reads (that is how it is read), else the text. */
  opens: string
  /** `revision 3`, or `the entry's own text`. */
  label: string
  branch: string
  /** The text stands on a branch the selected one was cut from, not on its own line (itself or a branch merged in). */
  fromAncestor: boolean
  title: string
  isRead: boolean
  isShown: boolean
  isDeleted: boolean
  /** The other branch's text a conflict names. */
  isRival: boolean
}

/**
 * The texts of an entry the selected branch sees, in the branch's own order — the one it reads first — or `[]` when
 * there is nothing to choose among: an entry without revisions, or one text only. `shown` is the text the panel has
 * open; `entryFqn` the entry's address.
 */
export function lineTextRows(
  detail: { line_texts?: LineText[] } & Pick<KnowledgeItem, 'revision_conflict'>,
  shown: ShownText,
  entryFqn: string,
): LineTextRow[] {
  const texts = detail.line_texts ?? []
  if (texts.length < 2) return []
  const rival = withoutProject(conflictOf(detail))
  const open = shown.kind === 'own-address' ? withoutProject(shown.address) : ''
  return texts.map((text) => {
    const address = withoutProject(text.address)
    return {
      key: text.address,
      opens: text.read_here ? entryFqn : text.address,
      label: address.endsWith(HEAD_TEXT_SUFFIX) ? "the entry's own text" : `revision ${textLabel(address)}`,
      branch: text.branch,
      fromAncestor: text.hops > 0,
      title: text.title,
      isRead: text.read_here,
      isShown: open ? address === open : text.read_here,
      isDeleted: text.tombstone,
      isRival: rival !== '' && address === rival,
    }
  })
}
