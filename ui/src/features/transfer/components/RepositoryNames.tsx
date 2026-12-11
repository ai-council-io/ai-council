import { AlertTriangle } from 'lucide-react'
import type { ReactNode } from 'react'

/**
 * Repository names as an import or a copy reads them — one rendering for the preview of a copy
 * and for the result of a run, so the two never name the same rename differently.
 */

/** `a`, `b`, `c` — each name as code. */
export function RepositoryList({ names }: { names: string[] }) {
  return (
    <>
      {names.map((name, i) => (
        <span key={name}>
          {i > 0 && ', '}
          <code className="rounded bg-muted px-1">{name}</code>
        </span>
      ))}
    </>
  )
}

/** `keycloak` to `keycloak-bench`, `docs` to `docs-site` — source name to the target's. */
export function RenameList({ renames }: { renames: [string, string][] }) {
  return (
    <>
      {renames.map(([from, to], i) => (
        <span key={from}>
          {i > 0 && ', '}
          <code className="rounded bg-muted px-1">{from}</code> to{' '}
          <code className="rounded bg-muted px-1">{to}</code>
        </span>
      ))}
    </>
  )
}

/** A warning line: repositories the target has nothing to match with, so their references bind nothing. */
export function UnmappedNotice({ children }: { children: ReactNode }) {
  return (
    <p className="flex items-start gap-1.5 text-amber-700 dark:text-amber-400">
      <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
      <span>{children}</span>
    </p>
  )
}
