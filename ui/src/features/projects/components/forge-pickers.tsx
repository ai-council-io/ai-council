import { useMemo, useState } from 'react'
import { Link as RouterLink } from 'react-router'
import { Loader2, AlertTriangle, Link2 } from 'lucide-react'
import { SearchInput } from '@/components/common/SearchInput'
import { useForgeRepos, useResolveForgeRepo } from '../api/use-forge-repos'
import { looksLikeRepoAddress } from '../lib/repo-address'
import type { ForgeProvider, ForgeRepo } from '@/types/api'
import { extractApiError } from '@/lib/api-errors'
import { cn } from '@/lib/utils'

// Shared forge provider/repo pickers — consumed by both
// `NewProjectFromForgeDialog` (create a project from a forge repo) and
// `ConnectToForgeDialog` (link an existing local project to a forge repo).
// Kept here so the two flows present an identical picker without duplicating
// markup.

/** Provider choice identity inside the pickers. GitLab is user-scoped
 *  (no installation_id). GitHub is per-installation — each installation
 *  becomes its own choice because repo sets don't overlap across installs. */
export interface ProviderChoice {
  provider: ForgeProvider
  installation_id: string
  label: string
  repos_count: number
}


export function SectionHeader({
  num,
  label,
  state,
  summary,
  onChange,
}: {
  num: string
  label: string
  state: 'pending' | 'active' | 'done'
  summary?: string
  onChange?: () => void
}) {
  return (
    <div className="flex items-baseline gap-3">
      <span
        className={cn(
          'font-mono text-xs tracking-[0.2em]',
          state === 'done'
            ? 'text-foreground/70'
            : state === 'active'
              ? 'text-foreground'
              : 'text-muted-foreground/50',
        )}
      >
        {num}
      </span>
      <span
        className={cn(
          'text-sm font-mono uppercase tracking-[0.18em]',
          state === 'pending'
            ? 'text-muted-foreground/60'
            : 'text-foreground',
        )}
      >
        {label}
      </span>
      {summary && (
        <span className="text-xs text-muted-foreground truncate">
          <span className="text-muted-foreground/50 px-1">»</span>
          <span className="font-mono text-foreground/90">{summary}</span>
        </span>
      )}
      {onChange && (
        <button
          type="button"
          onClick={onChange}
          className="ml-auto font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70 hover:text-foreground"
        >
          ✎ change
        </button>
      )}
    </div>
  )
}

export function StatusDot({
  filled,
  tone,
}: {
  filled: boolean
  tone: 'private' | 'default'
}) {
  return (
    <span
      aria-hidden="true"
      className={cn(
        filled
          ? tone === 'private'
            ? 'text-amber-500 dark:text-amber-400'
            : 'text-emerald-500 dark:text-emerald-400'
          : 'text-muted-foreground/40',
      )}
    >
      ●
    </span>
  )
}

export function ProviderPicker({
  choices,
  selected,
  onSelect,
}: {
  choices: ProviderChoice[]
  selected: ProviderChoice | null
  onSelect: (c: ProviderChoice) => void
}) {
  return (
    <div className="mt-3 space-y-1">
      {choices.map((c) => {
        const key = `${c.provider}:${c.installation_id}`
        const selKey = selected
          ? `${selected.provider}:${selected.installation_id}`
          : ''
        const isSelected = key === selKey
        return (
          <button
            key={key}
            type="button"
            onClick={() => onSelect(c)}
            className={cn(
              'flex w-full items-center justify-between gap-3 rounded-sm border-l-2 px-3 py-2 text-left transition-colors',
              isSelected
                ? 'border-l-foreground bg-muted/60'
                : 'border-l-transparent hover:bg-muted/30',
            )}
          >
            <span className="font-mono text-sm text-foreground">{c.label}</span>
            <span className="font-mono text-[11px] uppercase tracking-[0.18em] text-muted-foreground">
              {c.repos_count || '—'}{' '}
              {c.repos_count === 1 ? 'repo' : 'repos'}
            </span>
          </button>
        )
      })}
    </div>
  )
}

/** Where a picked repository came from: the connection's own listing, or a pasted link to
 *  one the listing does not hold (read-only when the forge says so, or when the App is not
 *  installed on it). */
export type RepoOrigin = 'listing' | 'link'

export function RepoPicker({
  provider,
  installationId = '',
  selected,
  onSelect,
}: {
  provider: ForgeProvider
  installationId?: string
  selected: ForgeRepo | null
  onSelect: (r: ForgeRepo, origin: RepoOrigin) => void
}) {
  const { data, isLoading, isError } = useForgeRepos(provider, installationId)
  const resolve = useResolveForgeRepo(provider)
  const [query, setQuery] = useState('')
  const [linkRefusal, setLinkRefusal] = useState<string | null>(null)

  const filtered = useMemo(() => {
    const repos = data?.repos ?? []
    const q = query.trim().toLowerCase()
    if (!q) return repos
    return repos.filter(
      (r) =>
        r.full_name.toLowerCase().includes(q) ||
        r.description.toLowerCase().includes(q),
    )
  }, [data, query])

  // A pasted address the listing does not hold exactly — offered as its own row. The forge
  // decides what it names; a repository that turns out to be in the listing after all is
  // reported as picked from the listing, so no read-only note is shown for it.
  const offerLink =
    looksLikeRepoAddress(query) &&
    !filtered.some((r) => r.full_name.toLowerCase() === query.trim().toLowerCase())

  const pickByLink = async () => {
    setLinkRefusal(null)
    try {
      const repo = await resolve.mutateAsync(query.trim())
      const listed = data?.repos.some((r) => r.provider_repo_id === repo.provider_repo_id)
      onSelect(repo, listed ? 'listing' : 'link')
    } catch (err) {
      setLinkRefusal(extractApiError(err, 'Could not find that repository. Check the link.'))
    }
  }

  return (
    <div className="mt-3 space-y-3">
      <SearchInput
        value={query}
        onValueChange={(next) => {
          setQuery(next)
          if (linkRefusal) setLinkRefusal(null)
        }}
        placeholder="Search repositories, or paste a link…"
        inputClassName="font-mono text-sm"
        autoFocus
      />

      {offerLink && (
        <button
          type="button"
          onClick={() => void pickByLink()}
          disabled={resolve.isPending}
          className="flex w-full items-center gap-3 rounded-sm border border-dashed border-border/80 px-3 py-2 text-left transition-colors hover:bg-muted/30 disabled:cursor-wait"
        >
          <Link2 className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
          <code className="min-w-0 flex-1 truncate font-mono text-sm text-foreground">
            {query.trim()}
          </code>
          <span className="flex shrink-0 items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground">
            {resolve.isPending && <Loader2 className="h-3 w-3 animate-spin" />}
            {resolve.isPending ? 'resolving' : 'use by link'}
          </span>
        </button>
      )}

      {linkRefusal && (
        <div
          role="alert"
          className="flex items-start gap-2 rounded-sm border border-destructive/40 bg-destructive/5 p-3 text-sm"
        >
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-destructive" />
          <p className="min-w-0 break-words">{linkRefusal}</p>
        </div>
      )}

      {isLoading && (
        <div className="flex items-center justify-center gap-2 py-8 text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" />
          <span className="font-mono text-xs uppercase tracking-[0.18em]">
            fetching
          </span>
        </div>
      )}

      {isError && (
        <div className="flex items-start gap-2 rounded-sm border border-destructive/40 bg-destructive/5 p-3 text-sm">
          <AlertTriangle className="h-4 w-4 text-destructive mt-0.5 shrink-0" />
          <div>
            <p>Could not load repos from {provider}.</p>
            <p className="mt-1 text-xs text-muted-foreground">
              The forge-service may be unreachable. Check{' '}
              <RouterLink
                to="/settings/forges"
                className="underline underline-offset-2 hover:text-foreground"
              >
                Settings → Git Forges
              </RouterLink>
              .
            </p>
          </div>
        </div>
      )}

      {!isLoading && !isError && filtered.length === 0 && !offerLink && (
        <p className="py-6 text-center font-mono text-xs uppercase tracking-[0.18em] text-muted-foreground/60">
          {data?.repos.length ? 'no repos match the filter' : 'no repos visible to this installation'}
        </p>
      )}

      {filtered.length > 0 && (
        <div className="max-h-72 overflow-y-auto rounded-sm border border-border/60">
          <ul className="divide-y divide-border/50">
            {filtered.map((repo) => {
              const isSelected = selected?.provider_repo_id === repo.provider_repo_id
              return (
                <li key={repo.provider_repo_id}>
                  <button
                    type="button"
                    onClick={() => onSelect(repo, 'listing')}
                    className={cn(
                      'flex w-full items-start gap-3 px-3 py-2 text-left transition-colors',
                      isSelected
                        ? 'bg-muted/60'
                        : 'hover:bg-muted/30',
                    )}
                  >
                    <span className="pt-1 shrink-0" title={repo.private ? 'private' : 'public'}>
                      <StatusDot filled={repo.private} tone={repo.private ? 'private' : 'default'} />
                    </span>
                    <div className="min-w-0 flex-1">
                      <div className="flex items-baseline gap-2">
                        <code className="font-mono text-sm text-foreground truncate">
                          {repo.full_name}
                        </code>
                        <code className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70 shrink-0">
                          {repo.default_branch}
                        </code>
                      </div>
                      {repo.description && (
                        <p className="text-xs text-muted-foreground truncate mt-0.5">
                          {repo.description}
                        </p>
                      )}
                    </div>
                  </button>
                </li>
              )
            })}
          </ul>
        </div>
      )}
    </div>
  )
}
