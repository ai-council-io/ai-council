import type { UncommittedWork } from '@/types/api'

/**
 * What an entry written over its writer's uncommitted work is (R-KR-55): it describes code its line
 * does not hold yet, so a difference there is the work's absence, not the entry's error. The agent
 * surfaces say it in one sentence (`formatters.uncommitted_sentence`, the Read hook's
 * `_uncommitted`); the screen splits it into a badge and a notice, with the same facts.
 */

/** The listing badge, or null — an unread tree says nothing a reader scans for. */
export function uncommittedBadge(mark: UncommittedWork | null | undefined): string | null {
  if (mark?.state === 'waiting') return 'work not on line yet'
  if (mark?.state === 'overdue') return 'work not on line, 7 days'
  return null
}

/** The commit the writer stood on, as git shows it short. */
export function shortCommit(mark: UncommittedWork): string {
  return (mark.over ?? '').slice(0, 12)
}
