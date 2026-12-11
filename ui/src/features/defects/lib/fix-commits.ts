/**
 * Which commits on the page's branch say they fix an open defect (ADR-234 decision 5, DF-7.5) — the
 * block `list_defects` prints, read from the same answer (`GET /projects/<id>/defects/fix-commits`).
 *
 * The orchestrator computes it from git in Council's clones on every read; nothing is stored, and a
 * commit message is its author's claim, not evidence, so the page only proposes closing. What could
 * not be searched is said as such: a search that read nothing is never "no commit fixes it".
 */

/** The gateway's `FixCommitsResponse`, field for field. */
export interface FixCommitsAnswer {
  commits: { repo_id: string; sha: string; subject: string; defect_ids: string[] }[]
  repositories: { repo_id: string; repo_name: string; searched: string; shallow: boolean; reason: string }[]
  cut: boolean
  problem: string
  unreadable_reason: string
}

/** The search could not be asked, and why. */
export interface FixCommitsUnread {
  unread: string
}

export interface FixCommit {
  sha: string
  subject: string
  /** The repository's name, as the project lists it. */
  repo: string
  defectIds: string[]
}

export type FixCommitsVerdict =
  | { state: 'reading' }
  | { state: 'nothing-open' }
  | { state: 'unread'; cause: string }
  | {
      state: 'read'
      /** Commits naming at least one defect the page shows as open, newest first. */
      commits: FixCommit[]
      /** Each open defect a commit names → those commits. */
      byDefect: ReadonlyMap<string, FixCommit[]>
      /** Repositories git answered for. */
      searched: string[]
      shallow: string[]
      notSearched: { repo: string; reason: string }[]
      cut: boolean
    }

/** `activeIds` are the short ids of the open and in-progress defects the page asked about. */
export function fixCommitsVerdict(
  answer: FixCommitsAnswer | FixCommitsUnread | undefined,
  activeIds: readonly string[],
): FixCommitsVerdict {
  if (activeIds.length === 0) return { state: 'nothing-open' }
  if (!answer) return { state: 'reading' }
  if ('unread' in answer) return { state: 'unread', cause: answer.unread }
  const cause = answer.unreadable_reason || answer.problem
  if (cause) return { state: 'unread', cause }
  const commits = commitsNamingOpen(answer, new Set(activeIds))
  const byDefect = new Map<string, FixCommit[]>()
  for (const c of commits) for (const id of c.defectIds) byDefect.set(id, [...(byDefect.get(id) ?? []), c])
  const repos = answer.repositories
  return {
    state: 'read',
    commits,
    byDefect,
    searched: repos.filter((r) => r.searched && !r.reason).map((r) => r.repo_name),
    shallow: repos.filter((r) => r.shallow && !r.reason).map((r) => r.repo_name),
    notSearched: repos.filter((r) => r.reason).map((r) => ({ repo: r.repo_name, reason: r.reason })),
    cut: answer.cut,
  }
}

/** The answer's commits, each keeping only the open defects it names; a commit naming none is dropped. */
function commitsNamingOpen(answer: FixCommitsAnswer, active: ReadonlySet<string>): FixCommit[] {
  const names = new Map(answer.repositories.map((r) => [r.repo_id, r.repo_name]))
  return answer.commits
    .map((c) => ({
      sha: c.sha,
      subject: c.subject,
      repo: names.get(c.repo_id) ?? c.repo_id,
      defectIds: c.defect_ids.filter((id) => active.has(id)),
    }))
    .filter((c) => c.defectIds.length > 0)
}
