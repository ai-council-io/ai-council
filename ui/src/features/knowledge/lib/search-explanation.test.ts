import { describe, it, expect } from 'vitest'
import { explainSearch } from './search-explanation'
import type { KnowledgeItem, KnowledgeListResponse } from '@/types/api'

function item(fqn: string, title: string, tags: string[] = [], type = 'note'): KnowledgeItem {
  return {
    fqn,
    type,
    title,
    format: 'markdown',
    tags,
    authors: [],
    linked_count: 0,
    // See the sibling fixture in KnowledgePage.search.test.tsx: required fields,
    // null because nothing here reads a timestamp.
    created_at: null,
    updated_at: null,
    deleted_at: null,
  } as KnowledgeItem
}

function listing(over: Partial<KnowledgeListResponse> = {}): KnowledgeListResponse {
  return { entries: [], total: 0, by_type: {}, ...over }
}

describe('explainSearch', () => {
  it('says nothing at all when the box is empty', () => {
    // The control that matters: a page nobody searched must carry no notes,
    // otherwise every visit to the Knowledge page grows an explanation.
    expect(explainSearch(listing({ word_in_bodies: 9 }), '')).toEqual([])
    expect(explainSearch(listing({ word_in_bodies: 9 }), '   ')).toEqual([])
  })

  it('says nothing while the answer is still in flight', () => {
    expect(explainSearch(undefined, 'kubernetes')).toEqual([])
  })

  it('names the required words and the size of the union, using the SERVER split', () => {
    const notes = explainSearch(
      listing({ name_words: ['disk', 'cleanup'], partial_total: 14 }),
      // Deliberately NOT the same words: if the renderer ever re-split the box
      // it would print "agent, login" here and this assertion would catch it.
      'agent login',
    )
    const everyWord = notes.find((n) => n.kind === 'every-word')
    expect(everyWord?.text).toContain('disk, cleanup')
    expect(everyWord?.text).toContain('14 entries match at least one')
  })

  it('names the NARROWEST word, which is not the word that looks rarest', () => {
    // The measured failure this exists for: given `Short-FQN canonicalisation`
    // a reader picks `Short-FQN` — the distinctive-looking one — and gets a
    // second zero, because the only hit is on `canonicalisation`.
    const notes = explainSearch(
      listing({
        name_words: ['short-fqn', 'canonicalisation'],
        partial_total: 13,
        // Both counts positive on purpose: with one of them zero the "fewest
        // hits" rule and a "most hits" rule pick the same word, and the test
        // would survive the mutation that reverses it. Measured — that is
        // exactly what happened on the first version of this case.
        word_hits: [
          { word: 'short-fqn', entries: 12 },
          { word: 'canonicalisation', entries: 1 },
        ],
      }),
      'Short-FQN canonicalisation',
    )
    const selective = notes.find((n) => n.kind === 'selective-word')
    expect(selective?.text).toContain('canonicalisation')
    expect(selective?.text).toContain('1 entry')
    expect(selective?.text).not.toContain('short-fqn')
  })

  it('offers the tags that carry the word, and only real tag values', () => {
    const notes = explainSearch(
      listing({
        word_in_bodies: 27,
        word_in_tags: [
          { tag: 'agentmemory-adoption', entries: 5 },
          { tag: 'audit-agentmemory', entries: 2 },
          { tag: '', entries: 3 },
        ],
      }),
      'agentmemory',
    )
    const tags = notes.find((n) => n.kind === 'in-tags')
    expect(tags?.tags).toEqual(['agentmemory-adoption', 'audit-agentmemory'])
    // The word the caller just typed is never offered back: it is precisely
    // what matched nothing.
    expect(tags?.tags).not.toContain('agentmemory')
  })

  it('announces the alphabet boundary EVEN when the page is full', () => {
    // The whole point of AF-342: zero rows read as a question and the reader
    // keeps looking; ten rows read as a finished answer and they stop. This is
    // the case the old signposts were blind to.
    const notes = explainSearch(
      listing({
        entries: [item('a', 'Green coincidence')],
        total: 1,
        // The shape graph-service sends (`_titles_out_of_script`); an invented
        // `{total, script}` kept this test green while the page never drew the note.
        titles_out_of_script: { count: 38, query_scripts: ['latin'], tagged: 38, tagged_in_query_scripts: 38 },
      }),
      'green coincidence',
    )
    expect(notes.map((n) => n.kind)).toContain('out-of-script')
    const text = notes.find((n) => n.kind === 'out-of-script')?.text
    expect(text).toContain('38 titles carry no Latin letter')
    expect(text).toContain('type in their own alphabet')
  })

  it('names every alphabet of the query and invents no "other" one', () => {
    // A base can hold more than two alphabets; "the other one" has no meaning there.
    const notes = explainSearch(
      listing({
        titles_out_of_script: {
          count: 2, query_scripts: ['cyrillic', 'latin', 'old_italic'], tagged: 0, tagged_in_query_scripts: 0,
        },
      }),
      'зелёный green 𐌀',
    )
    const text = notes.find((n) => n.kind === 'out-of-script')?.text
    expect(text).toContain('2 titles carry no Cyrillic or Latin or Old Italic letter')
  })

  it('keeps the body and tag notes off a page that DID match by title', () => {
    // The server computes those two on the empty path alone, so printing them
    // above a matched page would be describing a previous answer.
    const notes = explainSearch(
      listing({
        entries: [item('a', 'Kubernetes rollout')],
        total: 1,
        word_in_bodies: 27,
        word_in_tags: [{ tag: 'k8s', entries: 4 }],
      }),
      'kubernetes',
    )
    expect(notes.map((n) => n.kind)).not.toContain('in-bodies')
    expect(notes.map((n) => n.kind)).not.toContain('in-tags')
  })

  it('reports retired matches, singular and plural, with the way to see them', () => {
    const one = explainSearch(listing({ deleted_matches: 1 }), 'budget')
    expect(one.find((n) => n.kind === 'deleted-matches')?.text)
      .toContain('1 retired entry matches')
    const many = explainSearch(listing({ deleted_matches: 4 }), 'budget')
    expect(many.find((n) => n.kind === 'deleted-matches')?.text)
      .toContain('4 retired entries match')
  })

  it('stays silent on a single-word query with no looser reading', () => {
    // `all` over one position IS `any`, so there is no partial page to explain
    // and a note here would be noise on the commonest search there is.
    const notes = explainSearch(
      listing({ name_words: ['kubernetes'], partial_total: 0 }),
      'kubernetes',
    )
    expect(notes.map((n) => n.kind)).not.toContain('every-word')
  })
})
