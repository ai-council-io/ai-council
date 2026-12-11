import type { OpenMergeRequest, RepoMergeRequests } from '../api/use-publish-review'
import type { ReviewedLine } from '../api/use-review-queue'
import { ATTENTION_ORDER, type ReviewCheck } from './merge-check'
import { FORGE_PROVIDERS, forgeSpec } from '@/lib/forge-providers'

export type { RepoMergeRequests }

/**
 * The review page's list: every CHANGE a person may want to review, whether or not
 * anyone has reviewed it yet.
 *
 * A branch is a pointer; what a person reviews is a change, and on a forge the
 * change has a name and a number — its merge request. So a reviewed branch with an
 * open merge request is shown AS that merge request, and an open merge request
 * nobody has reviewed is listed too: it is the next thing to look at, and a list of
 * reviewed branches alone never showed it.
 *
 * ## What this does NOT do
 *
 * It does not guess. "No merge request" is claimed only where it is known: the
 * repository's merge requests were read and none is open from the branch, or the
 * repository has no forge and cannot have one. A forge that could not be asked, or
 * has not answered yet, leaves the question open (`mergeRequestsKnown: false`), and
 * the card says nothing about it.
 */

export interface ReviewChange {
  /** The `?line=` value: one spelling for every row and every address. */
  key: string
  repoId: string
  branch: string
  /** The branch's stored review, or null when nobody has reviewed it. */
  line: ReviewedLine | null
  /** The open merge request from this branch, or null when there is none — or none is known. */
  mergeRequest: OpenMergeRequest | null
  /** Whether "no merge request" is a fact here rather than a question nobody could answer. */
  mergeRequestsKnown: boolean
  /** The forge behind the repository (`gitlab`, `github`), whose words the card speaks in. */
  provider?: string
}

export function changeKey(repoId: string, branch: string): string {
  return `${repoId}/${branch}`
}

/**
 * The line a merge request is reviewed on (ADR-181) — its source branch when it was opened
 * from this repository, the forge's own ref (`pull/53258`) when from a fork.
 *
 * The mirror of `listed_line` in `ai_council_shared.merge_request_lines`: an empty `line` from
 * a merge request NOT marked as a fork comes from a forge-service older than the field, and
 * every merge request it lists was reviewed on its source branch. An empty line on a fork means
 * "no line": the fork's branch name names nothing in this repository — two opened from a fork's
 * `main` would otherwise both be read as this repository's own base line.
 */
export function lineOf(mr: Pick<OpenMergeRequest, 'line' | 'source_branch' | 'source_is_fork'>): string {
  if (mr.line || mr.source_is_fork) return mr.line || ''
  return mr.source_branch
}

/**
 * Where a merge request's head comes from, as the forge itself writes it: the branch for one
 * opened from this repository, `owner:branch` for one from a fork (GitHub's own notation), and
 * the branch "from a fork" when the forge does not name the fork (GitLab, or a deleted one).
 */
export function sourceLabel(
  mr: Pick<OpenMergeRequest, 'source_branch' | 'source_is_fork' | 'source_repository'>,
): string {
  if (!mr.source_is_fork) return mr.source_branch
  const owner = (mr.source_repository || '').split('/')[0]
  return owner ? `${owner}:${mr.source_branch}` : `${mr.source_branch} from a fork`
}

/**
 * The merge request a line belongs to: the first open one reviewed on that line, in the
 * order the forge listed them. One rule for the list and for the publish road, so a card
 * and its panel can never name different merge requests.
 */
export function mergeRequestOf(
  open: readonly OpenMergeRequest[] | undefined,
  line: string,
): OpenMergeRequest | undefined {
  return open?.find((mr) => lineOf(mr) === line)
}

function reviewedAt(line: ReviewedLine | null): number {
  const at = line ? Date.parse(line.updated_at) : Number.NaN
  return Number.isNaN(at) ? Number.NEGATIVE_INFINITY : at
}

/**
 * The page's two groups: changes with an open merge request (newest merge request
 * first) and reviewed branches without one (most recently reviewed first; a
 * review with no recorded time goes last rather than being given one).
 */
export function reviewChanges(
  lines: readonly ReviewedLine[],
  listings: readonly RepoMergeRequests[],
): { withMergeRequest: ReviewChange[]; withoutMergeRequest: ReviewChange[] } {
  const byRepo = new Map(listings.map((l) => [l.repoId, l]))
  const reviewed = new Map(lines.map((l) => [changeKey(l.repo_id, l.branch), l]))

  const withMergeRequest: ReviewChange[] = []
  const seen = new Set<string>()
  for (const listing of listings) {
    for (const mr of listing.mergeRequests ?? []) {
      // By the LINE it is reviewed on, never the source branch: a fork's source branch is a
      // name in another repository (ADR-181). A fork the forge named no head for has no line
      // and no card — nothing here could review it.
      const onLine = lineOf(mr)
      if (!onLine) continue
      const key = changeKey(listing.repoId, onLine)
      // The first in the forge's order wins — the same one `mergeRequestOf` picks.
      if (seen.has(key)) continue
      seen.add(key)
      withMergeRequest.push({
        key,
        repoId: listing.repoId,
        branch: onLine,
        line: reviewed.get(key) ?? null,
        mergeRequest: mr,
        mergeRequestsKnown: true,
        provider: listing.provider,
      })
    }
  }
  withMergeRequest.sort(
    (a, b) => (b.mergeRequest?.number ?? 0) - (a.mergeRequest?.number ?? 0),
  )

  const withoutMergeRequest: ReviewChange[] = lines
    .filter((l) => !seen.has(changeKey(l.repo_id, l.branch)))
    .map((l) => {
      const listing = byRepo.get(l.repo_id)
      return {
        key: changeKey(l.repo_id, l.branch),
        repoId: l.repo_id,
        branch: l.branch,
        line: l,
        mergeRequest: null,
        mergeRequestsKnown:
          listing !== undefined && (!listing.askable || listing.mergeRequests !== undefined),
        provider: listing?.provider,
      }
    })
  withoutMergeRequest.sort(
    (a, b) => reviewedAt(b.line) - reviewedAt(a.line) || a.branch.localeCompare(b.branch),
  )

  return { withMergeRequest, withoutMergeRequest }
}

/** A change with the answer its card leads with, and the grades behind it. */
export interface CheckedChange {
  change: ReviewChange
  check: ReviewCheck
  bySeverity: Readonly<Record<string, number>>
}

export interface ChangeSection {
  key: 'attention' | 'passed' | 'branches' | 'unmatched'
  title: string
  items: CheckedChange[]
}

/**
 * The list as a person triages it: what needs them first, most urgent on top.
 *
 * On a project with a forge the question is "which merge requests need me", so
 * merge requests split into "Needs attention" and "Passed review", and reviewed
 * branches without a merge request keep a section of their own below — they are
 * not up for merging yet. A branch whose merge request is not KNOWN — the forge has
 * not answered yet, or refused — is not one of them: it goes last, under a title
 * that claims nothing about it. On a project of local repositories every change is
 * a branch, and they split the same two ways. A section with nothing in it is left
 * out; the order inside a section is `ATTENTION_ORDER`, then the more blocking
 * finding first (critical outranks any number of high), then the order the list
 * arrived in — newest merge request, most recently reviewed branch.
 */
export function changeSections(items: readonly CheckedChange[], grouped: boolean): ChangeSection[] {
  const urgency = (item: CheckedChange) => ATTENTION_ORDER.indexOf(item.check.status)
  const weight = (item: CheckedChange) => [
    item.bySeverity.critical ?? 0,
    item.bySeverity.high ?? 0,
  ]
  const sorted = [...items].sort((a, b) => {
    const byUrgency = urgency(a) - urgency(b)
    if (byUrgency !== 0) return byUrgency
    const [ac, ah] = weight(a)
    const [bc, bh] = weight(b)
    return bc - ac || bh - ah
  })
  const mergeable = grouped ? sorted.filter((i) => i.change.mergeRequest) : sorted
  const sections: ChangeSection[] = [
    {
      key: 'attention',
      title: 'Needs attention',
      items: mergeable.filter((i) => i.check.status !== 'passed'),
    },
    {
      key: 'passed',
      title: 'Passed review',
      items: mergeable.filter((i) => i.check.status === 'passed'),
    },
  ]
  if (grouped) {
    const branches = sorted.filter((i) => !i.change.mergeRequest)
    sections.push(
      {
        key: 'branches',
        title: 'Branches without a merge request',
        items: branches.filter((i) => i.change.mergeRequestsKnown),
      },
      {
        key: 'unmatched',
        title: 'Merge request not known',
        items: branches.filter((i) => !i.change.mergeRequestsKnown),
      },
    )
  }
  return sections.filter((section) => section.items.length > 0)
}

/**
 * The one sentence the list may say about open merge requests as a whole: that it
 * is still reading them, or — once every forge has answered — that none is open.
 *
 * It says nothing about a forge that refused (that repository's own notice names
 * it, and "none is open" would be a claim the refusal left unknown), nothing when
 * merge requests are listed and every forge has answered, and nothing on a project
 * whose repositories have no forge.
 */
/** How a merge request from a fork is named on the forges listed — every forge's way when one
 *  of them is not a forge this page knows. */
function forkLinesOf(providers: readonly (string | undefined)[]): string {
  const specs = providers.map(forgeSpec)
  const named = specs.every((spec) => spec !== undefined) ? specs : FORGE_PROVIDERS
  const prefixes = [...new Set(named.map((spec) => spec.forkLinePrefix))]
  return prefixes.map((prefix) => `${prefix}/<number>`).join(' or ')
}

/**
 * What the list says about a repository whose forge answered with a full page: the page shows
 * the most recently updated merge requests, and any other one is still reviewable — by its
 * line, under "Review a branch". Empty when no answer filled its page.
 */
export function cappedListingNote(
  listings: readonly RepoMergeRequests[],
  repoName: (repoId: string) => string,
): string {
  const full = listings.filter((l) => l.capped && l.mergeRequests !== undefined)
  if (full.length === 0) return ''
  const where = full.map((l) => repoName(l.repoId)).join(', ')
  const forkLine = forkLinesOf(full.map((l) => l.provider))
  return (
    `Showing the ${full[0].mergeRequests?.length ?? 0} most recently updated merge requests of ` +
    `${where}. Any other one can be reviewed under Review a branch: by its branch, or as ` +
    `${forkLine} when it was opened from a fork.`
  )
}

export function openMergeRequestsNote(
  listings: readonly RepoMergeRequests[],
  anyMergeRequest: boolean,
): string {
  const asked = listings.filter((l) => l.askable)
  if (asked.some((l) => l.mergeRequests === undefined && l.error == null)) {
    return 'Reading open merge requests…'
  }
  if (asked.length === 0 || anyMergeRequest) return ''
  return asked.every((l) => l.mergeRequests !== undefined) ? 'No merge request is open.' : ''
}
