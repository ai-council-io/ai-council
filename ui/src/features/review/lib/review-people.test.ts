import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import type { MergeRequestPerson, OpenMergeRequest } from '../api/use-publish-review'
import type { ReviewChange } from './review-changes'
import {
  authorFacets,
  authorOf,
  FACETS_LISTED,
  matchesAuthor,
  matchesReviewer,
  NO_REVIEWER,
  noReviewerFacetLabel,
  nobodyToReviewPhrase,
  personName,
  pickFacets,
  reviewerFacets,
  reviewersOf,
  reviewersPhrase,
  unknownPeopleNote,
} from './review-people'

/**
 * Who opened a change and who is asked to review it — one answer for the card, the panel and
 * the two filters, so none of them can name a different person than the others.
 *
 * Every pair below is an input where the careless answer and the honest one differ:
 *
 *     reviewers []        the forge said nobody        !=  reviewers unknown
 *     a branch            no merge request, no people  !=  a merge request by nobody
 *     a facet at 0        kept on screen               !=  dropped (the active one would vanish)
 */

function person(username: string, name = ''): MergeRequestPerson {
  return { username, name }
}

let seq = 0
function mrChange(
  people: { author?: MergeRequestPerson | null; reviewers?: MergeRequestPerson[] | null },
  provider = 'gitlab',
): ReviewChange {
  seq += 1
  const mergeRequest: OpenMergeRequest = {
    provider_mr_id: String(seq), number: seq, title: `mr ${seq}`, source_branch: `f/${seq}`,
    target_branch: 'main', web_url: '', head_sha: '', line: `f/${seq}`, source_is_fork: false,
    source_repository: '', ...people,
  }
  return {
    key: `repo/f/${seq}`, repoId: 'repo', branch: `f/${seq}`, line: null, mergeRequest,
    mergeRequestsKnown: true, provider,
  }
}

function branchChange(): ReviewChange {
  seq += 1
  return {
    key: `repo/b/${seq}`, repoId: 'repo', branch: `b/${seq}`, line: null, mergeRequest: null,
    mergeRequestsKnown: true, provider: 'gitlab',
  }
}

const DI = person('di', 'Дмитрий Иванов')
const AP = person('ap', 'Артем Соколов')
const DZ = person('dz', 'DimaZubakin')

describe('who a change names', () => {
  it('reads the author and the reviewers off the merge request', () => {
    const change = mrChange({ author: DI, reviewers: [AP, DZ] })

    expect(authorOf(change)).toEqual(DI)
    expect(reviewersOf(change)).toEqual([AP, DZ])
  })

  it('keeps "the forge said nobody" apart from "the forge did not say"', () => {
    expect(reviewersOf(mrChange({ author: DI, reviewers: [] }))).toEqual([])
    expect(reviewersOf(mrChange({ author: DI, reviewers: null }))).toBeNull()
    // An older gateway sends no key at all — the same "not said".
    expect(reviewersOf(mrChange({ author: DI }))).toBeNull()
  })

  it('names nobody for a branch without a merge request', () => {
    const change = branchChange()

    expect(authorOf(change)).toBeNull()
    expect(reviewersOf(change)).toBeNull()
  })

  it('reads an author with no handle as nobody, never as a person called ""', () => {
    expect(authorOf(mrChange({ author: person('') }))).toBeNull()
    expect(authorOf(mrChange({ author: null }))).toBeNull()
  })

  it('shows the display name, and the handle where the forge sends no name', () => {
    expect(personName(DI)).toBe('Дмитрий Иванов')
    expect(personName(person('shawkins'))).toBe('shawkins')
  })
})

describe('the filters match only what is known', () => {
  const mine = mrChange({ author: DI, reviewers: [AP] })
  const nobody = mrChange({ author: AP, reviewers: [] })
  const unsaid = mrChange({ author: AP, reviewers: null })
  const branch = branchChange()

  it('lets everything through when no filter is set', () => {
    for (const change of [mine, nobody, unsaid, branch]) {
      expect(matchesAuthor(change, '')).toBe(true)
      expect(matchesReviewer(change, '')).toBe(true)
    }
  })

  it('matches a person by handle', () => {
    expect(matchesAuthor(mine, 'di')).toBe(true)
    expect(matchesAuthor(nobody, 'di')).toBe(false)
    expect(matchesReviewer(mine, 'ap')).toBe(true)
    expect(matchesReviewer(nobody, 'ap')).toBe(false)
  })

  it('puts only a merge request the forge said nobody reviews under "no reviewer"', () => {
    expect(matchesReviewer(nobody, NO_REVIEWER)).toBe(true)
    // The control: an unanswered question is not "nobody", and a branch has no merge request.
    expect(matchesReviewer(unsaid, NO_REVIEWER)).toBe(false)
    expect(matchesReviewer(branch, NO_REVIEWER)).toBe(false)
    expect(matchesReviewer(mine, NO_REVIEWER)).toBe(false)
  })

  it('never matches a person against a change whose people are unknown', () => {
    expect(matchesAuthor(branch, 'di')).toBe(false)
    expect(matchesReviewer(unsaid, 'ap')).toBe(false)
  })

  it('cannot take a handle for the "no reviewer" key: neither forge starts a handle with "-"', () => {
    expect(NO_REVIEWER.startsWith('-')).toBe(true)
  })
})

describe('facets: the set from the base, the counts from the scope', () => {
  const a = mrChange({ author: DI, reviewers: [AP] })
  const b = mrChange({ author: DI, reviewers: [] })
  const c = mrChange({ author: AP, reviewers: [DZ, AP] })
  const d = mrChange({ author: DZ, reviewers: null })
  const base = [a, b, c, d, branchChange()]

  it('lists every author in the base, most merge requests first', () => {
    const facets = authorFacets(base, base, '')

    // Ties go by name as a person reads it: Latin sorts before Cyrillic in Unicode's order.
    expect(facets.map((f) => [f.key, f.count])).toEqual([['di', 2], ['dz', 1], ['ap', 1]])
  })

  it('counts within what the other filter leaves, and keeps a person at zero', () => {
    // The reviewer filter leaves only `c`: Dmitry has nothing there, and still stands at 0 —
    // a person vanishing from the list would take the way back with them.
    const scope = base.filter((change) => matchesReviewer(change, 'dz'))
    const facets = authorFacets(base, scope, '')

    expect(facets.map((f) => [f.key, f.count])).toEqual([['di', 0], ['dz', 0], ['ap', 1]])
  })

  it('keeps the active person on the list even when the base does not hold them', () => {
    // A link from yesterday, a person whose merge requests have all merged since.
    const facets = authorFacets(base, base, 'gone')

    expect(facets.find((f) => f.key === 'gone')).toEqual({
      key: 'gone', person: person('gone'), count: 0,
    })
  })

  it('lists reviewers, and "no reviewer" only where the forge said nobody', () => {
    const facets = reviewerFacets(base, base, '')

    expect(facets.map((f) => [f.key, f.count])).toEqual([
      [NO_REVIEWER, 1],
      ['ap', 2],
      ['dz', 1],
    ])
  })

  it('offers no "no reviewer" where no forge said nobody — unless it is the active one', () => {
    const allAnswered = [a, c, d]

    expect(reviewerFacets(allAnswered, allAnswered, '').map((f) => f.key)).not.toContain(NO_REVIEWER)
    expect(reviewerFacets(allAnswered, allAnswered, NO_REVIEWER)[0]).toEqual({
      key: NO_REVIEWER, person: null, count: 0,
    })
  })

  it('counts a person once per change, however often the forge lists them', () => {
    const twice = mrChange({ author: DI, reviewers: [AP, AP] })

    expect(reviewerFacets([twice], [twice], '').find((f) => f.key === 'ap')?.count).toBe(1)
  })
})

describe('the forge\'s own words', () => {
  it('says "review requested" for GitHub, which lists only reviews still requested', () => {
    expect(reviewersPhrase('github', 1)).toBe('review requested')
    expect(reviewersPhrase('github', 3)).toBe('review requested')
    expect(nobodyToReviewPhrase('github')).toBe('no review requested')
  })

  it('says "reviewer" for GitLab, whose reviewers stay after they reviewed', () => {
    expect(reviewersPhrase('gitlab', 1)).toBe('reviewer')
    expect(reviewersPhrase('gitlab', 2)).toBe('reviewers')
    expect(nobodyToReviewPhrase('gitlab')).toBe('no reviewer')
  })

  it('names the "nobody" facet in the words of the forges listed', () => {
    expect(noReviewerFacetLabel(['github'])).toBe('No review requested')
    expect(noReviewerFacetLabel(['gitlab'])).toBe('No reviewer')
    expect(noReviewerFacetLabel(['gitlab', 'github'])).toBe('No reviewer')
  })
})

describe('what the dropdown draws', () => {
  const facets = [person('ap', 'Артем Соколов'), person('di', 'Дмитрий Иванов'), person('shawkins')]
    .map((p, i) => ({ key: p.username, person: p, count: 3 - i }))

  it('finds a person by name or by handle, in any case', () => {
    expect(pickFacets(facets, 'артем', '', 10).shown.map((f) => f.key)).toEqual(['ap'])
    expect(pickFacets(facets, 'SHAW', '', 10).shown.map((f) => f.key)).toEqual(['shawkins'])
    expect(pickFacets(facets, 'di', '', 10).shown.map((f) => f.key)).toEqual(['di'])
  })

  it('draws at most the limit, says how many more, and never hides the active one', () => {
    const picked = pickFacets(facets, '', 'shawkins', 1)

    expect(picked.shown.map((f) => f.key)).toEqual(['ap', 'shawkins'])
    expect(picked.more).toBe(1)
  })
})

describe('what the list says it hides', () => {
  const branch = branchChange()
  const unsaid = mrChange({ author: DI, reviewers: null })
  const known = mrChange({ author: DI, reviewers: [AP] })
  const changes = [branch, unsaid, known]

  it('says nothing when no filter is set', () => {
    expect(unknownPeopleNote(changes, { author: '', reviewer: '' })).toBe('')
  })

  it('counts what a filter hides because nobody is known, not what it hides by choice', () => {
    expect(unknownPeopleNote(changes, { author: 'ap', reviewer: '' })).toBe(
      '1 change without a known author is not shown.',
    )
    expect(unknownPeopleNote(changes, { author: '', reviewer: 'ap' })).toBe(
      '2 changes without known reviewers are not shown.',
    )
    expect(unknownPeopleNote(changes, { author: 'di', reviewer: 'ap' })).toBe(
      '2 changes without a known author or reviewers are not shown.',
    )
  })
})

/**
 * Ten times the most open merge requests measured in one repository (`tests/scale_profile.py`,
 * `OPEN_MERGE_REQUESTS`, keycloak), with keycloak's measured spread of authors — 66 distinct in
 * 100 pull requests. What breaks at that size is not arithmetic but the dropdown: every distinct
 * person drawn as a menu row.
 */
describe('at ten times the largest measured volume', () => {
  const profile = readFileSync(resolve(process.cwd(), '../tests/scale_profile.py'), 'utf-8')
  const read = (name: string) => {
    const found = profile.match(new RegExp(`^${name} = ([\\d_]+)`, 'm'))
    if (!found) throw new Error(`${name} is not in tests/scale_profile.py`)
    return Number(found[1].replaceAll('_', ''))
  }
  const total = read('OPEN_MERGE_REQUESTS') * read('HEADROOM')
  const distinct = Math.round((total * 66) / 100)
  const base = Array.from({ length: total }, (_, i) =>
    mrChange({
      author: person(`author-${i % distinct}`, `Author ${i % distinct}`),
      reviewers: i % 7 === 0 ? [] : [person(`rev-${i % 211}`), person(`rev-${(i * 3) % 211}`)],
    }),
  )

  it('counts every merge request exactly once per facet', () => {
    const authors = authorFacets(base, base, '')

    expect(authors).toHaveLength(distinct)
    expect(authors.reduce((sum, f) => sum + f.count, 0)).toBe(total)
  })

  it('draws a bounded number of rows however many people there are', () => {
    const picked = pickFacets(authorFacets(base, base, ''), '', 'author-3000', FACETS_LISTED)

    expect(picked.shown.length).toBeLessThanOrEqual(FACETS_LISTED + 1)
    expect(picked.shown.map((f) => f.key)).toContain('author-3000')
    expect(picked.more).toBe(distinct - picked.shown.length)
  })
})
