import type { ClaimState, Verdict } from '../api/use-knowledge-review-journal'

/**
 * What review did to an entry, in the words the journal says it (ADR-195 §7, KC-2.19, KR-32): the rail a
 * journal row earns and its sentences.
 *
 * `fine` — review found the entry holds; `attention` — it is marked outdated, the code diverges from it,
 * or a pair verdict marks it; `neutral` — nothing to compare (a measurement, an archived position, one
 * only compared with another entry, a verdict nothing applied). A kind this module does not know keeps
 * the neutral rail and its own name, so a new kind is visible rather than painted as fine. Review never
 * rewrites or hides an entry: these are marks beside it. What a reader on a branch is told about an
 * entry today arrives with the entry (delivery); the catalogue that worded it here went with the Marks
 * tab (KR-32).
 */
export type Rail = 'fine' | 'attention' | 'neutral'

export interface LabelWords {
  rail: Rail
  /** One line: what the reader is told. */
  headline: string
  /** The reviewer's words for what the code does, when there are any. */
  detail: string
}

export function shortSha(sha: string): string {
  return sha.slice(0, 8)
}

/**
 * The label a journal row's resulting position earned when it was written — read off the state
 * itself, because the journal shows what the verdict decided, not what a reader sees today.
 */
export function stateRail(state: ClaimState | null): Rail {
  if (state === null || state.archived_at) return 'neutral'
  if (state.diverges_since) return 'attention'
  if (state.kind === 'measurement') return 'neutral'
  return 'fine'
}

/**
 * Whether the commit checked is older than the entry — the same order graph-service derives the
 * reader's label from (`code_predates_claim`); null when either time is missing or unreadable.
 */
export function codePredatesEntry(state: Pick<ClaimState, 'code_committed_at' | 'written_at'>): boolean | null {
  const code = Date.parse(state.code_committed_at)
  const written = Date.parse(state.written_at)
  if (Number.isNaN(code) || Number.isNaN(written)) return null
  return code < written
}

export function stateWords(state: ClaimState): string {
  if (state.archived_at) return `Archived${state.archive_reason ? `: ${state.archive_reason}` : ''}`
  if (!state.kind) return 'Compared with another entry — no code checked'
  if (state.kind === 'measurement') return `Measured ${state.measured_at.slice(0, 10)}`
  const at = shortSha(state.diverges_since || state.verified_commit)
  if (state.diverges_since) {
    const older = codePredatesEntry(state) === true ? ' — code older than the entry, which may describe work not committed then' : ''
    return state.kind === 'decision'
      ? `Marked: the code diverges from this decision at ${at}${older}`
      : `Marked outdated at ${at}${older}`
  }
  return `Holds at the code of ${at}`
}

const INVERSE: Record<string, string> = { replaces: 'replaced_by', replaced_by: 'replaces' }

/**
 * Whether a pair verdict weighed two texts of ONE entry — a revision conflict (ADR-233 BR-D5): its other side is
 * the rival text's own address of that entry, `<entry>@<n>` or `<entry>@head`, not another entry.
 */
export function isTwoTextsOfOneEntry(verdict: Verdict): boolean {
  const entry = verdict.entry_fqn ?? ''
  return verdict.form === 'pair' && entry !== '' && (verdict.other_entry_fqn ?? '').startsWith(`${entry}@`)
}

/** What review found about two texts of one entry; it marks no position, so it is said, not ruled (BR-4.6b-2b-2). */
const TWO_TEXTS: Record<string, [Rail, string]> = {
  replaces: ['attention', 'the text its branch reads supersedes the other'],
  replaced_by: ['attention', 'the other text supersedes the one its branch reads'],
  disputes: ['attention', 'the two texts contradict each other'],
  alongside: ['neutral', 'the two texts agree — one text made from both would lose nothing'],
}

/** A pair verdict about two entries, read from the side of the one it is shown beside (`verdictWords`). */
function pairWords(verdict: Verdict, otherName: string, aboutOther: boolean): LabelWords {
  const fallback = ((aboutOther ? verdict.entry_fqn : verdict.other_entry_fqn) ?? '').split('/').at(-1)
  const other = otherName || fallback || 'the other entry'
  const what = verdict.what ?? ''
  const relation = aboutOther ? (INVERSE[verdict.relation ?? ''] ?? verdict.relation) : verdict.relation
  switch (relation) {
    case 'replaces':
      return { rail: 'attention', headline: `Supersedes «${other}»`, detail: what }
    case 'replaced_by':
      return { rail: 'attention', headline: `Superseded by «${other}»`, detail: what }
    case 'disputes':
      return { rail: 'attention', headline: `Disputes «${other}» — both are marked`, detail: what }
    default:
      return { rail: 'neutral', headline: `Stands alongside «${other}» — nothing to mark`, detail: '' }
  }
}

function twoTextsWords(verdict: Verdict, otherName: string): LabelWords {
  const address = verdict.other_entry_fqn ?? ''
  const label = address.slice(address.lastIndexOf('@') + 1)
  const other = otherName ? `«${otherName}»` : label === 'head' ? "the entry's own text" : `revision ${label}`
  const [rail, found] = TWO_TEXTS[verdict.relation ?? ''] ?? ['neutral', 'reviewed together']
  return {
    rail,
    headline: `Two branches' texts of this entry: ${found} (the other: ${other})`,
    detail: rail === 'neutral' ? '' : (verdict.what ?? ''),
  }
}

/**
 * One task verdict, said as what review found — the rail it earns and its sentence (KC-2.19).
 *
 * A pair verdict is said from the side of the entry it is read beside: `aboutOther` reads it from the
 * other entry's side, so «supersedes» becomes «superseded by» — in whole or in part, `detail` holds the
 * reviewer's words (KR-41). `otherName` names the entry across.
 */
export function verdictWords(verdict: Verdict, otherName = '', aboutOther = false): LabelWords {
  if (isTwoTextsOfOneEntry(verdict)) return twoTextsWords(verdict, otherName)
  if (verdict.form === 'pair') return pairWords(verdict, otherName, aboutOther)
  const what = verdict.what ?? ''
  if (verdict.form === 'code') {
    const kind = KIND_WORDS[verdict.kind ?? ''] ?? verdict.kind ?? ''
    if (verdict.still_holds === 'no') {
      const promised = verdict.divergence === 'promised_not_done' ? ' — promised, not done' : ''
      return verdict.kind === 'decision'
        ? { rail: 'attention', headline: `The code diverges from this decision${promised}`, detail: what }
        : { rail: 'attention', headline: `Outdated${promised}`, detail: what }
    }
    if (verdict.still_holds === 'not_checkable') {
      return { rail: 'neutral', headline: `The code can neither confirm nor refute it (${kind})`, detail: '' }
    }
    return { rail: 'fine', headline: `Still holds (${kind})`, detail: '' }
  }
  return {
    rail: 'neutral',
    headline: 'A verdict of the withdrawn open review — it is closed, not applied',
    detail: '',
  }
}

export const KIND_WORDS: Record<string, string> = {
  code_description: 'describes code',
  decision: 'decision',
  measurement: 'measurement',
}

export const RAIL_CLASS: Record<Rail, string> = {
  fine: 'border-emerald-500/70',
  attention: 'border-amber-500/70',
  neutral: 'border-foreground/40',
}

/** Text tone per rail — `-700` in light theme: `-600` fails 4.5:1 on the page (2026-08-26). */
export const RAIL_TONE: Record<Rail, string> = {
  fine: 'text-emerald-700 dark:text-emerald-400',
  attention: 'text-amber-700 dark:text-amber-400',
  neutral: 'text-muted-foreground',
}
