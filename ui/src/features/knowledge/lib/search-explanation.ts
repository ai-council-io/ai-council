import type { KnowledgeListResponse } from '@/types/api'

/**
 * Turns the server's own account of a `name_match` filter into the lines a
 * person needs (AF-118).
 *
 * ## Why this is a renderer and not a search
 *
 * Every fact here is READ off the response. The one thing this module must
 * never do is decide what a query means: the words come from `name_words`, the
 * counts from `word_hits` / `partial_total` / `word_in_bodies`, the tags from
 * `word_in_tags`. A browser that re-split the phrase would be a second
 * expansion implementation in a second service, free to describe a different
 * question than the one that was answered (AF-30) — the same defect one hop
 * further out.
 *
 * ## Why the notes are NOT gated on the page being empty
 *
 * Every signpost on this listing used to be armed for the empty page, and that
 * economy is backwards: zero rows read as a QUESTION and the reader keeps
 * looking, while ten rows read as a FINISHED ANSWER and they stop (AF-342).
 * The alphabet boundary in particular is at its most expensive above a full
 * page — the reader is certain, and wrong. So a note is emitted whenever the
 * server supplied the fact, and only the facts the server itself computes on
 * the empty path alone are absent when the title half matched.
 */
export interface SearchNote {
  /** Stable id — the tests name it and React keys on it. */
  kind:
    | 'every-word'
    | 'selective-word'
    | 'out-of-script'
    | 'in-bodies'
    | 'in-tags'
    | 'deleted-matches'
  /** The sentence a person reads. */
  text: string
  /** Tags offered as a next step — every one is a value the tag filter answers for. */
  tags?: string[]
}

function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`
}

/** `old_italic` → `Old Italic` — the server's script name as a person reads it (`text_script.script_label`). */
function scriptLabel(script: string): string {
  return script
    .split('_')
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join(' ')
}

/** Titles no letter of the query's alphabets reaches — any script, named from the answer. */
function outOfScriptNote(data: KnowledgeListResponse): SearchNote | null {
  const count = data.titles_out_of_script?.count ?? 0
  const scripts = (data.titles_out_of_script?.query_scripts ?? []).filter((s) => s.length > 0)
  if (count <= 0 || scripts.length === 0) return null
  return {
    kind: 'out-of-script',
    text:
      `${plural(count, 'title carries', 'titles carry')} no ` +
      `${scripts.map(scriptLabel).join(' or ')} letter at all, so this box ` +
      `cannot reach them however you word it — type in their own alphabet to ` +
      `reach them.`,
  }
}

/**
 * The NARROWEST word of the query, and how many entries it reaches.
 *
 * Why a word rather than the union's size: an agent handed `partial_total` for
 * `Short-FQN canonicalisation` picked `Short-FQN` — the word that LOOKED most
 * selective — and got a second zero, because the one matching entry matched on
 * `canonicalisation`. A size says how big the union is; only a word says which
 * one to keep.
 *
 * Words with no hits are skipped, so on that case this names the only word
 * that HAS one. It is phrased as "narrowest" and not "the hit" because both
 * words usually have hits: measured live on `disk cleanup`, disk=5 and
 * cleanup=9, and "the hit is on disk" would have said cleanup had none.
 */
function bestWord(
  hits: { word?: string; entries?: number }[],
): { word: string; entries: number } | null {
  let best: { word: string; entries: number } | null = null
  for (const hit of hits) {
    const word = hit.word ?? ''
    const entries = hit.entries ?? 0
    if (!word || entries <= 0) continue
    // A tie keeps the FIRST, which is the order the caller typed: with nothing
    // to separate two words, the one they led with is the one they meant.
    if (!best || entries < best.entries) best = { word, entries }
  }
  return best
}

export function explainSearch(
  data: KnowledgeListResponse | undefined,
  query: string,
): SearchNote[] {
  const notes: SearchNote[] = []
  if (!data || !query.trim()) return notes

  const words = data.name_words ?? []
  const partial = data.partial_total ?? 0

  // The server computes these on the empty path alone, so reading them above a
  // matched page would be describing a previous answer, not this one.
  const titlesEmpty = (data.entries?.length ?? 0) === 0

  if (titlesEmpty && words.length > 1 && partial > 0) {
    notes.push({
      kind: 'every-word',
      text:
        `No title carries every word — ${words.join(', ')}. ` +
        `${plural(partial, 'entry matches', 'entries match')} at least one.`,
    })
    const best = bestWord(data.word_hits ?? [])
    if (best) {
      notes.push({
        kind: 'selective-word',
        text:
          `Narrowest of your words: “${best.word}” — ` +
          `${plural(best.entries, 'entry', 'entries')}.`,
      })
    }
  }

  const outOfScript = outOfScriptNote(data)
  if (outOfScript) notes.push(outOfScript)

  if (titlesEmpty) {
    const inBodies = data.word_in_bodies ?? 0
    if (inBodies > 0) {
      notes.push({
        kind: 'in-bodies',
        text:
          `This box reads TITLES. ${plural(inBodies, 'entry uses', 'entries use')} ` +
          'the word in the BODY — open one and read, or ask the base a question.',
      })
    }
    const tags = (data.word_in_tags ?? [])
      .map((t) => t.tag ?? '')
      .filter((t) => t.length > 0)
    if (tags.length > 0) {
      notes.push({ kind: 'in-tags', text: 'Carried as a tag by:', tags })
    }
  }

  const retired = data.deleted_matches ?? 0
  if (retired > 0) {
    notes.push({
      kind: 'deleted-matches',
      text:
        `${plural(retired, 'retired entry matches', 'retired entries match')} ` +
        `this search and ${retired === 1 ? 'is' : 'are'} not listed. ` +
        `Turn on “deleted” to see ${retired === 1 ? 'it' : 'them'}.`,
    })
  }

  return notes
}
