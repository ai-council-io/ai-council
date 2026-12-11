import { ExternalLink } from 'lucide-react'

import { extractApiError } from '@/lib/api-errors'
import { cn } from '@/lib/utils'
import { useGitHubAppInstallations, type AppInstallation } from '../api/use-forges'

/**
 * The App's installations as GitHub lists them, each beside Council's record of it (ADR-172).
 *
 * What it does NOT do: record anything. An installation GitHub knows and Council does not is
 * recorded the way every installation is — someone who manages the App on that account presses
 * the install button of this GitHub section, picks the account on GitHub, and Save brings them
 * back through the Setup URL. GitHub checks there that they may; a button here could not. The
 * unrecorded row says exactly that, where it is read.
 *
 * Why it exists: on 2026-09-28 the App was installed while its Setup URL was missing — GitHub
 * listed the installation, Council never heard of it, and nothing said so.
 */

const DATE = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', year: 'numeric' })

function installedOn(epoch: number | null): string {
  return epoch ? DATE.format(new Date(epoch * 1000)) : '—'
}

function repositories(selection: string): string {
  if (selection === 'all') return 'all repositories'
  if (selection === 'selected') return 'selected repositories'
  return 'repositories —'
}

function InstallationRow({ installation }: { installation: AppInstallation }) {
  const { recorded } = installation
  const account = installation.account_login || installation.installation_id
  return (
    <li
      data-testid="app-installation"
      className={cn(
        'border-l-2 py-2.5 pl-4',
        recorded ? 'border-emerald-500/60' : 'border-amber-500/70',
      )}
    >
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className="min-w-0 break-all font-medium text-foreground">{account}</span>
        <span className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70">
          {installation.account_type.toLowerCase() || 'account'}
        </span>
        {installation.suspended && (
          <span className="font-mono text-[10px] uppercase tracking-[0.18em] text-destructive">
            suspended on github
          </span>
        )}
        <span
          className={cn(
            'ml-auto shrink-0 font-mono text-[10px] uppercase tracking-[0.18em]',
            recorded ? 'text-emerald-600 dark:text-emerald-400' : 'text-amber-600 dark:text-amber-400',
          )}
        >
          {recorded ? 'recorded' : 'not recorded in AI Council'}
        </span>
      </div>
      <div className="mt-1 flex flex-wrap items-baseline gap-x-4 gap-y-1 font-mono text-[11px] text-muted-foreground">
        <span>{repositories(installation.repository_selection)}</span>
        <span>installed {installedOn(installation.installed_at)}</span>
        <span>
          id <span className="text-foreground/80">{installation.installation_id}</span>
        </span>
        {recorded && (
          <span className="min-w-0 break-all">
            for{' '}
            <span className="text-foreground/80">
              {installation.recorded_for_email ?? installation.recorded_for_user_id ?? '—'}
            </span>
          </span>
        )}
        {installation.html_url && (
          <a
            href={installation.html_url}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1 underline-offset-2 hover:text-foreground hover:underline"
          >
            open on GitHub
            <ExternalLink className="h-3 w-3 shrink-0" aria-hidden="true" />
          </a>
        )}
      </div>
      {!recorded && (
        <p
          data-testid="app-installation-remedy"
          className="mt-2 max-w-xl text-sm leading-relaxed text-muted-foreground"
        >
          GitHub has this installation and never brought anyone back to AI Council for it —
          usually because the App had no Setup URL when it was installed. Someone who manages
          the App on {account}: press install (or add) at the top of this GitHub section, choose{' '}
          {account} on GitHub, and press Save there. AI Council records the installation for you.
        </p>
      )}
    </li>
  )
}

export function GitHubAppInstallations() {
  const { data, isLoading, isError, error } = useGitHubAppInstallations()
  const unrecorded = data ? data.installations.filter((i) => !i.recorded).length : 0

  let summary = ''
  if (data) {
    const found = data.installations.length
    if (found === 0) summary = 'none on GitHub'
    else if (unrecorded === 0) summary = `${found} on GitHub · all recorded`
    else summary = `${found} on GitHub · ${unrecorded} not recorded`
  }

  return (
    <div className="mt-6 border-t border-border/40 pt-4" data-testid="app-installations">
      <div className="mb-2 flex flex-wrap items-baseline gap-3 font-mono text-[10px] uppercase tracking-[0.22em] text-muted-foreground/60">
        <span>installations on github</span>
        {data && (
          <span
            data-testid="app-installations-summary"
            className={cn(
              'normal-case tracking-[0.04em]',
              unrecorded > 0 ? 'text-amber-600 dark:text-amber-400' : 'text-muted-foreground',
            )}
          >
            {summary}
          </span>
        )}
      </div>
      <p className="mb-3 max-w-xl text-sm leading-relaxed text-muted-foreground">
        Where GitHub says this App is installed, beside what AI Council recorded. AI Council records an
        installation only when GitHub brings the person back through the Setup URL.
      </p>

      {isLoading && <p className="text-sm text-muted-foreground">Asking GitHub…</p>}

      {isError && (
        <p
          data-testid="app-installations-error"
          className="border-l-2 border-amber-500/70 py-1 pl-4 text-sm leading-relaxed text-muted-foreground"
        >
          The installations could not be read, so nothing is shown rather than a list with wrong
          marks: {extractApiError(error, 'no reason was given.')}
        </p>
      )}

      {data && data.installations.length === 0 && (
        <p
          data-testid="app-installations-empty"
          className="text-sm leading-relaxed text-muted-foreground"
        >
          GitHub reports this App is not installed on any account yet — press install at the top
          of this GitHub section.
        </p>
      )}

      {data && data.installations.length > 0 && (
        <ul className="space-y-1.5">
          {data.installations.map((installation) => (
            <InstallationRow key={installation.installation_id} installation={installation} />
          ))}
        </ul>
      )}

      {data && !data.complete && (
        <p
          data-testid="app-installations-partial"
          className="mt-3 text-xs leading-relaxed text-muted-foreground"
        >
          GitHub holds more installations than one read takes; the first{' '}
          {data.installations.length} are shown.
        </p>
      )}
    </div>
  )
}
