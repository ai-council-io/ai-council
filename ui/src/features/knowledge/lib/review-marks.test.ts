/**
 * KR-42: the words a person is told beside an entry for each mark knowledge review set — the same set
 * mcp-server's `review_marks` tells an agent, in the page's words ("this branch" where the agent reads
 * "your code"). The claims are what the producer hands the page: saved from the stand's gateway, and
 * for the one kind the stand did not hold (`check_pending`) made by graph-service's own `claim_payload`
 * (`__fixtures__/review-claims.json` names where each was taken).
 *
 * What turns these red: a mark kind left unsaid; a mark said on an entry review found to hold; the
 * agent's order lost; a warning told in the neutral tone or the other way round; the caveat about an
 * earlier text missing, or printed beside nothing.
 */
import { describe, expect, it } from 'vitest'

import type { ReviewClaim } from '@/types/api'
import fixtures from './__fixtures__/review-claims.json'
import { EARLIER_TEXT, reviewBadges, reviewMarks, saysEarlierText } from './review-marks'

type Fixture = { source: string; claim: ReviewClaim }
const F = fixtures as unknown as Record<string, Fixture>

function claim(name: string): ReviewClaim {
  return F[name].claim
}

function heads(c: ReviewClaim) {
  return reviewMarks(c).map((m) => m.head)
}

describe('a label review set on the code', () => {
  it('says an outdated description and what the code does now', () => {
    const c = claim('outdated')
    const [mark] = reviewMarks(c)
    expect(mark.head).toBe(`Outdated at ${c.label!.commit.slice(0, 8)}`)
    expect(mark.lines).toEqual([`The code now: ${c.label!.divergence.trim()}`])
    expect(mark.tone).toBe('warning')
  })

  it('says it was found on other code than the branch read, when it was', () => {
    const [mark] = reviewMarks(claim('outdated_on_other_code'))
    expect(mark.lines.at(-1)).toBe("Found on other code than this branch's — read the code.")
    const [diverging] = reviewMarks(claim('diverges_on_other_code'))
    expect(diverging.lines.at(-1)).toBe("Found on other code than this branch's — read the code.")
  })

  it('says the code diverges from a decision, or from a description, by the position\'s kind', () => {
    const c = claim('diverges_decision')
    const [mark] = reviewMarks(c)
    expect(mark.head).toBe(`The code diverges from this decision at ${c.label!.commit.slice(0, 8)}`)
    expect(mark.lines).toEqual([c.label!.divergence.trim()])
    const asDescription = reviewMarks({ ...c, kind: 'code_description' })[0]
    expect(asDescription.head).toBe(`The code diverges from this description at ${c.label!.commit.slice(0, 8)}`)
    expect(mark.tone).toBe('warning')
  })

  it('says the code checked is older than the entry, when it is', () => {
    const [mark] = reviewMarks(claim('diverges_code_predates_entry'))
    expect(mark.lines).toContain(
      'The code checked is older than the entry, which may describe work not committed then.',
    )
    expect(reviewMarks(claim('diverges_decision'))[0].lines.join(' ')).not.toMatch(/older than the entry/)
  })

  it('says a decision\'s code moved since it was checked, and that nothing re-reviews it', () => {
    const c = claim('other_code_decision')
    const [mark] = reviewMarks(c)
    expect(mark.head).toBe(
      `A decision; the code under it has moved since it was checked (${c.label!.commit.slice(0, 8)})`,
    )
    expect(mark.lines).toEqual([
      `${c.label!.differs.length} symbol(s) changed on this branch — it is not re-reviewed against code; read the code.`,
    ])
    expect(mark.tone).toBe('warning')
  })

  it('says a description held on other code, counting what changed in the right number', () => {
    const c = claim('other_code_description')
    const [mark] = reviewMarks(c)
    expect(mark.head).toBe(`Held on other code (${c.label!.commit.slice(0, 8)})`)
    expect(mark.lines).toEqual([
      `${c.label!.differs.length} symbols have changed on this branch since — read the code.`,
    ])
    const one = { ...c, label: { ...c.label!, differs: c.label!.differs.slice(0, 1) } }
    expect(reviewMarks(one)[0].lines).toEqual(['1 symbol has changed on this branch since — read the code.'])
  })

  it('says how much of a held check is not compared with this branch yet, in the right number', () => {
    const one = reviewMarks(claim('pending_one'))[0]
    expect(one.head).toBe('Held at c0ffee12; not fully compared with this branch yet')
    expect(one.lines).toEqual(["1 of 1 symbol it names is not compared with this branch's code — read it yourself."])
    expect(one.tone).toBe('neutral')
    const three = reviewMarks(claim('pending_three'))[0]
    expect(three.lines).toEqual([
      "2 of 3 symbols it names are not compared with this branch's code — read them yourself.",
    ])
  })

  it('dates a measurement, and says when the date is unknown', () => {
    const c = claim('measured')
    const [mark] = reviewMarks(c)
    expect(mark.head).toBe(`Measured ${c.label!.measured_at.slice(0, 10)}`)
    expect(mark.tone).toBe('neutral')
    expect(reviewMarks({ ...c, label: { ...c.label!, measured_at: '' } })[0].head).toBe('Measured at an unknown date')
  })

  it('names a commit it was not given as unnamed', () => {
    const c = claim('outdated')
    expect(reviewMarks({ ...c, label: { ...c.label!, commit: '' } })[0].head).toBe('Outdated at an unnamed commit')
  })

  it('names a label kind this page does not know, rather than saying nothing', () => {
    const c = claim('outdated')
    const [mark] = reviewMarks({ ...c, label: { ...c.label!, kind: 'brand_new_kind' } })
    expect(mark.head).toBe('Review label: brand_new_kind')
    expect(mark.tone).toBe('neutral')
  })

  it('says nothing of an entry review found to hold, or never checked on code', () => {
    expect(reviewMarks(claim('verified_earlier_text'))).toEqual([])
    expect(reviewMarks(claim('not_checked_on_code'))).toEqual([])
    expect(reviewMarks(undefined)).toEqual([])
    expect(reviewMarks(null)).toEqual([])
  })
})

describe('a relation review found between two entries', () => {
  it('says the dispute in the reviewer\'s words, the other entry named', () => {
    const c = claim('disputed')
    const [mark] = reviewMarks(c)
    const other = c.disputes![0]
    expect(mark.head).toBe(`Disputed by ${other.title}:`)
    expect(mark.other?.relation.fqn).toBe(other.fqn)
    expect(mark.lines).toEqual([other.wording.trim()])
    expect(mark.tone).toBe('warning')
    const unworded = reviewMarks({ ...c, disputes: [{ ...other, wording: '' }] })[0]
    expect(unworded.head).toBe(`Disputed by ${other.title}`)
    expect(unworded.lines).toEqual(['Read both before relying on either.'])
  })

  it('says both sides of a supersession as KR-41 did, the superseded side first', () => {
    const c = claim('superseded')
    const marks = reviewMarks(c)
    const by = c.replaced_by![0]
    const over = c.replaces![0]
    expect(marks.map((m) => m.tone)).toEqual(['warning', 'neutral'])
    expect(marks[0].head).toBe(`Superseded by ${by.title}:`)
    expect(marks[0].lines).toEqual([by.wording.trim()])
    expect(marks[1].head).toBe(`Supersedes ${over.title} since ${over.since_commit.slice(0, 8)}:`)
  })
})

describe('the tone of each mark', () => {
  it('warns of what to trust less — the marks an agent is told with ⚠ — and says the rest neutrally', () => {
    const tones: Record<string, string[]> = {
      outdated: ['warning'],
      outdated_on_other_code: ['warning'],
      diverges_decision: ['warning'],
      diverges_on_other_code: ['warning'],
      diverges_code_predates_entry: ['warning', 'neutral'],
      other_code_decision: ['warning'],
      other_code_description: ['warning'],
      pending_one: ['neutral'],
      pending_three: ['neutral'],
      measured: ['neutral'],
      disputed: ['warning'],
      superseded: ['warning', 'neutral'],
    }
    for (const [name, expected] of Object.entries(tones)) {
      expect(reviewMarks(claim(name)).map((m) => m.tone), name).toEqual(expected)
    }
  })
})

describe('the order and the caveat', () => {
  it('keeps the agent\'s order: the label, superseded by, the dispute, supersedes', () => {
    const c = claim('diverges_code_predates_entry')
    const d = claim('disputed').disputes!
    const s = claim('superseded')
    const all: ReviewClaim = { ...c, replaced_by: s.replaced_by, disputes: d }
    expect(heads(all).map((h) => h.split(' ')[0])).toEqual(['The', 'Superseded', 'Disputed', 'Supersedes'])
  })

  it('says review read an earlier text only beside a mark', () => {
    const marked = claim('diverges_on_other_code')
    expect(marked.label!.of_earlier_text).toBe(true)
    expect(saysEarlierText(marked)).toBe(true)
    const unmarked = claim('verified_earlier_text')
    expect(unmarked.label!.of_earlier_text).toBe(true)
    expect(saysEarlierText(unmarked)).toBe(false)
    expect(saysEarlierText(claim('pending_one'))).toBe(false)
    expect(EARLIER_TEXT).toBe('Review read an earlier version of this entry; it was edited since.')
  })
})

describe('the listing\'s badges', () => {
  it('carries the badges mcp-server prints, each titled with its mark\'s head', () => {
    const cases: [string, string][] = [
      ['outdated', 'outdated'],
      ['diverges_decision', 'code diverges'],
      ['other_code_description', 'checked on other code'],
      ['pending_one', 'not compared yet'],
      ['disputed', 'disputed'],
      ['superseded', 'superseded, whole or part'],
    ]
    for (const [name, text] of cases) {
      const c = claim(name)
      const badges = reviewBadges(c)
      expect(badges.map((b) => b.text), name).toEqual([text])
      if (text !== 'superseded, whole or part') {
        expect(badges[0].title, name).toBe(reviewMarks(c).map((m) => m.head).join('\n'))
      }
    }
  })

  it('titles the superseded badge with the reviewer\'s words, as KR-41 did', () => {
    const c = claim('superseded')
    const by = c.replaced_by![0]
    expect(reviewBadges(c)[0].title).toBe(`Superseded by ${by.title}: ${by.wording.trim()}`)
  })

  it('carries no badge for a measurement, a hold, or the superseding side alone', () => {
    expect(reviewBadges(claim('measured'))).toEqual([])
    expect(reviewBadges(claim('verified_earlier_text'))).toEqual([])
    expect(reviewBadges({ ...claim('superseded'), replaced_by: [] })).toEqual([])
    expect(reviewBadges(undefined)).toEqual([])
  })
})
