/**
 * Which text of an entry a reader got among its revisions (ADR-233), as graph-service puts it on the entry it
 * hands over — the listing row (`KnowledgeItem`) and the read by address (`KnowledgeDetail`) declare these keys.
 *
 * - `revision` — the address of the text read: a branch's revision `<entry>@<n>`, the head's `<entry>@head` when
 *   the head was asked for by its own address, empty when the line reads the entry's own text.
 * - `revision_conflict` — the address of another branch's text of the same entry that conflicts with the one read
 *   (BR-D5): both were edited from the same text and both reached the reader's line; empty for none.
 * - `revision_conflict_review` — what knowledge review found about those two texts (BR-4.6b-2b-2); absent while
 *   it has not answered.
 */

/** Knowledge review's verdict on two texts of one entry. The relation reads from the text the line reads first. */
export interface RevisionConflictReview {
  relation: string
  /** The reviewer's own words about what differs. */
  what?: string | null
  answered_at?: string | null
  request?: string | null
}

/**
 * One text of an entry the reader's line sees (BR-4.7b), as graph-service lists them beside a read by address
 * (`revision_select.LINE_TEXTS`), ranked as the line chooses: the first is the text the line reads.
 */
export interface LineText {
  /** The address that reads this text: `<entry>@<n>` for a branch's revision, `<entry>@head` for the entry's own. */
  address: string
  /** The branch the text stands on for this reader. */
  branch: string
  /** How far that branch is from the reader's: 0 for the reader's own, more for a branch it was cut from. */
  hops: number
  title: string
  content_hash: string
  /** The text is a branch's deletion of the entry. */
  tombstone: boolean
  /** The text the reader's line reads. */
  read_here: boolean
}

/**
 * The texts of an entry its reader's line sees — on a read by address of an entry with revisions; absent for an
 * entry without them, where there is nothing to choose among.
 */
export interface LineTextsCarried {
  line_texts?: LineText[]
}
