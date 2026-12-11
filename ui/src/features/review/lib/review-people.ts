import type { MergeRequestPerson } from '../api/use-publish-review'
import type { ReviewChange } from './review-changes'

/**
 * Who opened a change and who is asked to review it — ONE answer for the card, the open panel
 * and the two filters, so none of them can name a different person than the others.
 *
 * ## What it does NOT know
 *
 * - **Anything about a branch without a merge request.** Only a merge request names an author
 *   and reviewers; a reviewed branch has neither, and a filter on people hides it
 *   (`unknownPeopleNote` says how many).
 * - **On GitHub, who already reviewed.** GitHub's listing names reviews still REQUESTED and
 *   drops a person the moment they submit one (10 of 10 pull requests sampled 2026-09-30), so
 *   there `reviewers` means "review requested from" — and is worded so (`reviewersPhrase`).
 * - **Whether a reviewer approved.** Neither listing carries it.
 *
 * "Nobody" and "not said" stay apart throughout: `[]` is the forge saying nobody is asked to
 * review; `null` is a forge (or a gateway) that did not answer, and it never reads as "no
 * reviewer".
 */

/**
 * The `?reviewer=` value for "nobody is asked to review". A handle can never take it: GitLab and
 * GitHub both refuse a username that starts with `-`.
 */
export const NO_REVIEWER = '-none'

/** How many people a filter's dropdown draws before the rest are left to its search. */
export const FACETS_LISTED = 50

/** The two filters, as the address holds them; `''` is "everyone". */
export interface PeopleFilter {
  author: string
  reviewer: string
}

/** Who opened the change; `null` when nobody is known — a branch, or a forge that named nobody. */
export function authorOf(change: ReviewChange): MergeRequestPerson | null {
  const author = change.mergeRequest?.author
  return author && author.username ? author : null
}

/**
 * Who is asked to review the change: `[]` when the forge said nobody, `null` when nobody knows —
 * a branch without a merge request, or a forge that did not answer.
 */
export function reviewersOf(change: ReviewChange): readonly MergeRequestPerson[] | null {
  const reviewers = change.mergeRequest?.reviewers
  return Array.isArray(reviewers) ? reviewers : null
}

/** The name a person reads: the display name, or the handle where the forge sends none. */
export function personName(person: MergeRequestPerson): string {
  return person.name || person.username
}

export function matchesAuthor(change: ReviewChange, author: string): boolean {
  if (!author) return true
  return authorOf(change)?.username === author
}

export function matchesReviewer(change: ReviewChange, reviewer: string): boolean {
  if (!reviewer) return true
  const reviewers = reviewersOf(change)
  if (reviewers === null) return false
  return reviewer === NO_REVIEWER
    ? reviewers.length === 0
    : reviewers.some((r) => r.username === reviewer)
}

/** One entry of a filter: a person, or — `person: null` — "no reviewer". */
export interface PersonFacet {
  /** The value the address holds for it. */
  key: string
  person: MergeRequestPerson | null
  /** Changes in scope it matches. Zero is drawn, never dropped. */
  count: number
}

/**
 * The facet shape the project's filters share: the SET comes from `base` (everything listed),
 * the COUNTS from `scope` (what the other filter leaves), so a person does not vanish from under
 * the cursor when the other filter moves. The active person stays even when the base no longer
 * holds them (a link from yesterday), at zero — a filter that cannot be seen cannot be cleared.
 * Ordered by how many changes the person has in the base, then by name.
 */
function personFacets(
  base: readonly ReviewChange[],
  scope: readonly ReviewChange[],
  active: string,
  peopleOf: (change: ReviewChange) => readonly MergeRequestPerson[],
): PersonFacet[] {
  const known = new Map<string, { person: MergeRequestPerson; weight: number }>()
  for (const change of base) {
    for (const person of distinct(peopleOf(change))) {
      const entry = known.get(person.username)
      if (entry === undefined) known.set(person.username, { person, weight: 1 })
      else entry.weight += 1
    }
  }
  if (active && active !== NO_REVIEWER && !known.has(active)) {
    known.set(active, { person: { username: active, name: '' }, weight: 0 })
  }
  const counts = new Map<string, number>()
  for (const change of scope) {
    for (const person of distinct(peopleOf(change))) {
      counts.set(person.username, (counts.get(person.username) ?? 0) + 1)
    }
  }
  return [...known.values()]
    .sort((a, b) => b.weight - a.weight || personName(a.person).localeCompare(personName(b.person)))
    .map(({ person }) => ({ key: person.username, person, count: counts.get(person.username) ?? 0 }))
}

/** A forge may list one person twice; a change counts once per person. */
function distinct(people: readonly MergeRequestPerson[]): MergeRequestPerson[] {
  const seen = new Set<string>()
  return people.filter((p) => !seen.has(p.username) && seen.add(p.username))
}

export function authorFacets(
  base: readonly ReviewChange[],
  scope: readonly ReviewChange[],
  active: string,
): PersonFacet[] {
  return personFacets(base, scope, active, (change) => {
    const author = authorOf(change)
    return author ? [author] : []
  })
}

/**
 * Reviewers, with "no reviewer" first — offered only where some forge SAID nobody (or when it is
 * the active choice): a change whose reviewers are unknown belongs to no entry at all.
 */
export function reviewerFacets(
  base: readonly ReviewChange[],
  scope: readonly ReviewChange[],
  active: string,
): PersonFacet[] {
  const people = personFacets(base, scope, active, (change) => reviewersOf(change) ?? [])
  const nobodyAsked = (change: ReviewChange) => reviewersOf(change)?.length === 0
  if (active !== NO_REVIEWER && !base.some(nobodyAsked)) return people
  return [{ key: NO_REVIEWER, person: null, count: scope.filter(nobodyAsked).length }, ...people]
}

/** The words a forge uses for who is asked to review, as the card says them. */
export function reviewersPhrase(provider: string | undefined, count: number): string {
  if (provider === 'github') return 'review requested'
  return count === 1 ? 'reviewer' : 'reviewers'
}

export function nobodyToReviewPhrase(provider: string | undefined): string {
  return provider === 'github' ? 'no review requested' : 'no reviewer'
}

/** The "nobody" entry's label, in the words of the forges listed. */
export function noReviewerFacetLabel(providers: readonly (string | undefined)[]): string {
  return providers.length > 0 && providers.every((p) => p === 'github')
    ? 'No review requested'
    : 'No reviewer'
}

/**
 * What a dropdown draws: the entries matching `query` (by name or handle, any case), at most
 * `limit` of them, plus the active one wherever it stands — and how many more the search holds.
 * Keycloak alone lists 66 authors in 100 pull requests; drawing every one as a menu row is what
 * a filter must not cost.
 */
export function pickFacets(
  facets: readonly PersonFacet[],
  query: string,
  active: string,
  limit: number,
): { shown: PersonFacet[]; more: number } {
  const needle = query.trim().toLocaleLowerCase()
  const matching = needle
    ? facets.filter(
        (f) =>
          f.person !== null
          && (f.person.username.toLocaleLowerCase().includes(needle)
            || f.person.name.toLocaleLowerCase().includes(needle)),
      )
    : facets
  const shown = matching.slice(0, limit)
  const activeFacet = matching.find((f) => f.key === active)
  if (activeFacet && !shown.includes(activeFacet)) shown.push(activeFacet)
  return { shown, more: matching.length - shown.length }
}

/**
 * The one line saying what a filter hides because nobody is KNOWN for it — branches without a
 * merge request, merge requests whose forge did not answer — as opposed to what it hides by
 * choice. Empty when no filter is set or nothing was hidden that way.
 */
export function unknownPeopleNote(changes: readonly ReviewChange[], filter: PeopleFilter): string {
  const hidden = changes.filter(
    (change) =>
      (filter.author !== '' && authorOf(change) === null)
      || (filter.reviewer !== '' && reviewersOf(change) === null),
  ).length
  if (hidden === 0) return ''
  const what = filter.author && filter.reviewer
    ? 'a known author or reviewers'
    : filter.author
      ? 'a known author'
      : 'known reviewers'
  return hidden === 1
    ? `1 change without ${what} is not shown.`
    : `${hidden} changes without ${what} are not shown.`
}
