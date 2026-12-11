import { Link } from 'react-router'

import { Button } from '@/components/ui/button'
import { systemHealthHref } from '@/features/admin/system-health/lib/address'
import { useAuth } from '@/features/auth/hooks/use-auth'
import { answeredNotFound, extractApiError } from '@/lib/api-errors'
import type { Project } from '@/types/api'

/**
 * What a project page shows in place of a project it cannot show.
 *
 * What it does NOT do: tell a deleted project from one that never existed once the page has been
 * reloaded. The server answers both with the same 404 — and a project of a company the reader is
 * not in as well — so only a page that SAW the deletion can say "deleted". After a reload it says
 * "not here", which is true in every one of those cases.
 *
 * A 404 is an answer, not a failure to load. Shown as one, it told the admin whose deletion had
 * just finished that something went wrong (2026-09-28, the stalled-purge check of ADR-180). Only a
 * real failure — a 5xx, no answer at all — is drawn as an error, in the server's words.
 *
 * "Saw the deletion" is the last project the query read carrying a deletion mark, stopped or
 * running: nothing clears that mark but the deletion finishing, so a 404 after it is that
 * deletion's end. TanStack keeps a query's last data when a refetch fails, which is what hands
 * the page both halves (pinned in `use-project-purge.test.tsx`).
 */
export function ProjectUnavailable({
  error,
  lastSeen,
}: {
  error: unknown
  /** The last project the page read, if it read one before the answer changed. */
  lastSeen: Project | undefined
}) {
  const { isAdmin } = useAuth()

  if (!answeredNotFound(error)) {
    return (
      <div className="p-6">
        <div className="rounded-lg border border-destructive/50 bg-destructive/10 p-6 text-center">
          <p className="text-sm text-destructive">
            Failed to load project: {extractApiError(error, 'Not found')}
          </p>
        </div>
      </div>
    )
  }

  const deleted = lastSeen?.purge?.kind === 'delete' ? lastSeen : null

  return (
    <div className="p-6">
      <div
        className="max-w-2xl space-y-3 border-l-2 border-border py-1 pl-5"
        data-testid="project-unavailable"
      >
        <h1 className="text-lg font-semibold tracking-tight">
          {deleted ? `${deleted.name} was deleted` : 'This project is not here'}
        </h1>
        <p className="text-sm leading-relaxed text-muted-foreground">
          {deleted
            ? 'Every step of the deletion finished, the record last. Its knowledge and ' +
              'conventions were archived before anything was removed; an admin can download ' +
              'the archive from System Health.'
            : 'It may have been deleted, or it belongs to a company you are not in.'}
        </p>
        <div className="flex flex-wrap gap-2 pt-1">
          <Button asChild variant="outline" size="sm">
            <Link to="/">All projects</Link>
          </Button>
          {deleted && isAdmin && (
            <Button asChild variant="ghost" size="sm">
              <Link to={systemHealthHref('data')}>Open the archive</Link>
            </Button>
          )}
        </div>
      </div>
    </div>
  )
}
