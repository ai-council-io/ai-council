import { useEffect, useMemo, useState } from 'react'
import { Link as RouterLink } from 'react-router'
import { Lock, GitBranch, Loader2, AlertTriangle } from 'lucide-react'
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { ScrollArea } from '@/components/ui/scroll-area'
import { useForgeConnections } from '@/features/settings/forges/api/use-forges'
import { useForgeBranches } from '../api/use-forge-repos'
import {
  ProviderPicker,
  RepoPicker,
  SectionHeader,
  type ProviderChoice,
  type RepoOrigin,
} from './forge-pickers'
import { choicesFromConnections } from '../lib/forge-choices'
import type {
  ForgeBranch,
  ForgeProjectSelection,
  ForgeProvider,
  ForgeRepo,
} from '@/types/api'
import { cn } from '@/lib/utils'

interface NewProjectFromForgeDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  onSelect: (selection: ForgeProjectSelection) => void
}

// --------------------------------------------------------------------------- #
// Branch step                                                                 #
// --------------------------------------------------------------------------- #

function BranchPicker({
  provider,
  repo,
  selectedBranch,
  onSelect,
}: {
  provider: ForgeProvider
  repo: ForgeRepo
  selectedBranch: string
  onSelect: (branchName: string) => void
}) {
  const { data, isLoading, isError } = useForgeBranches(provider, repo.provider_repo_id)

  // Preselect default branch on first load if caller hasn't chosen yet.
  useEffect(() => {
    if (!selectedBranch && repo.default_branch) {
      onSelect(repo.default_branch)
    }
  }, [selectedBranch, repo.default_branch, onSelect])

  const branches: ForgeBranch[] = data?.branches ?? []

  return (
    <div className="mt-3 space-y-2">
      {isLoading && (
        <div className="flex items-center gap-2 py-3 text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" />
          <span className="font-mono text-xs uppercase tracking-[0.18em]">
            resolving branches
          </span>
        </div>
      )}
      {isError && (
        <div className="rounded-sm border border-destructive/40 bg-destructive/5 p-3 text-sm">
          <p>Could not list branches; will use the default.</p>
          <p className="mt-1 text-xs font-mono text-muted-foreground">
            {repo.default_branch}
          </p>
        </div>
      )}
      {!isLoading && !isError && branches.length > 0 && (
        <ScrollArea className="max-h-48 rounded-sm border border-border/60">
          <ul className="divide-y divide-border/50">
            {branches.map((b) => {
              const isSelected = b.name === selectedBranch
              const isDefault = b.name === repo.default_branch
              return (
                <li key={b.name}>
                  <button
                    type="button"
                    onClick={() => onSelect(b.name)}
                    className={cn(
                      'flex w-full items-center justify-between gap-3 px-3 py-2 text-left transition-colors',
                      isSelected ? 'bg-muted/60' : 'hover:bg-muted/30',
                    )}
                  >
                    <div className="flex items-center gap-2 min-w-0">
                      <GitBranch className="h-3.5 w-3.5 text-muted-foreground shrink-0" />
                      <code className="font-mono text-sm text-foreground truncate">
                        {b.name}
                      </code>
                      {isDefault && (
                        <span className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70 shrink-0">
                          default
                        </span>
                      )}
                      {b.protected && (
                        <Lock className="h-3 w-3 text-amber-500 dark:text-amber-400 shrink-0" aria-label="protected" />
                      )}
                    </div>
                    <code className="font-mono text-[10px] text-muted-foreground tabular-nums shrink-0">
                      {b.head_sha.slice(0, 7)}
                    </code>
                  </button>
                </li>
              )
            })}
          </ul>
        </ScrollArea>
      )}
    </div>
  )
}

// --------------------------------------------------------------------------- #
// Main dialog                                                                 #
// --------------------------------------------------------------------------- #

export function NewProjectFromForgeDialog({
  open,
  onOpenChange,
  onSelect,
}: NewProjectFromForgeDialogProps) {
  const {
    data: connectionsData,
    isLoading: connectionsLoading,
    isError: connectionsError,
  } = useForgeConnections()

  const choices = useMemo(
    () => choicesFromConnections(connectionsData?.connections ?? []),
    [connectionsData],
  )

  const [providerChoice, setProviderChoice] = useState<ProviderChoice | null>(null)
  const [repo, setRepo] = useState<ForgeRepo | null>(null)
  const [repoOrigin, setRepoOrigin] = useState<RepoOrigin>('listing')
  const [branch, setBranch] = useState<string>('')

  // Reset state on each false→true transition of `open`. Implemented via a
  // previous-value sentinel during render rather than useEffect, so it never
  // produces a transient mismatched paint.
  const [openSnapshot, setOpenSnapshot] = useState(open)
  if (openSnapshot !== open) {
    setOpenSnapshot(open)
    if (open) {
      setProviderChoice(null)
      setRepo(null)
      setBranch('')
    }
  }

  const stepProvider: 'pending' | 'active' | 'done' = providerChoice ? 'done' : 'active'
  const stepRepo: 'pending' | 'active' | 'done' = !providerChoice
    ? 'pending'
    : repo
      ? 'done'
      : 'active'
  const stepBranch: 'pending' | 'active' | 'done' = !repo
    ? 'pending'
    : branch
      ? 'done'
      : 'active'

  const canConfirm = Boolean(providerChoice && repo && branch)
  // A repository the connection may not write to: said before the project is created, so
  // "cannot push" is a known property of the project rather than a surprise at the first
  // commit (ADR-172). A GitHub App's token is not told its permissions, so for a GitHub
  // repository outside the installation the origin is what we know.
  const readOnly =
    repo !== null &&
    (repo.writable === false ||
      (repoOrigin === 'link' && repo.writable !== true))

  const handleConfirm = () => {
    if (!providerChoice || !repo || !branch) return
    onSelect({
      provider: providerChoice.provider,
      provider_repo_id: repo.provider_repo_id,
      full_name: repo.full_name,
      canonical_url: repo.canonical_url,
      default_branch: repo.default_branch,
      selected_branch: branch,
      installation_id: providerChoice.installation_id,
    })
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl gap-0 p-0 overflow-hidden">
        {/* Top hairline */}
        <div className="h-0.5 w-full bg-gradient-to-r from-foreground/40 via-foreground to-foreground/20" />

        <div className="px-6 pt-5 pb-4 border-b border-border/60">
          <div className="flex items-baseline gap-3">
            <span className="font-mono text-[10px] uppercase tracking-[0.22em] text-muted-foreground/60">
              workspace
            </span>
            <span className="text-muted-foreground/30">/</span>
            <span className="font-mono text-[10px] uppercase tracking-[0.22em] text-muted-foreground/60">
              new-project
            </span>
            <span className="text-muted-foreground/30">/</span>
            <span className="font-mono text-[10px] uppercase tracking-[0.22em] text-muted-foreground/60">
              from-forge
            </span>
          </div>
          <DialogTitle className="mt-2 text-xl font-semibold tracking-tight">
            Select a forge repository
          </DialogTitle>
          <DialogDescription className="mt-1 text-xs text-muted-foreground">
            The repository becomes the project's FIRST repository — more can
            be added later in the Repositories panel. Nothing is cloned yet;
            AI Council just records where to fetch from.
          </DialogDescription>
        </div>

        {/* Body */}
        <div className="px-6 py-4 space-y-5 max-h-[60vh] overflow-y-auto">
          {/* Guard: no forges connected */}
          {!connectionsLoading && choices.length === 0 && !connectionsError && (
            <div className="rounded-sm border border-border/60 bg-muted/20 p-4">
              <p className="font-mono text-xs uppercase tracking-[0.18em] text-muted-foreground">
                · no forges connected
              </p>
              <p className="mt-2 text-sm">
                Connect a forge in Settings → Git Forges before picking a repo.
              </p>
              <Button asChild variant="outline" size="sm" className="mt-3 font-mono text-[11px] uppercase tracking-[0.18em]">
                <RouterLink to="/settings/forges">
                  open settings →
                </RouterLink>
              </Button>
            </div>
          )}

          {connectionsError && (
            <div className="flex items-start gap-2 rounded-sm border border-destructive/40 bg-destructive/5 p-3 text-sm">
              <AlertTriangle className="h-4 w-4 text-destructive mt-0.5 shrink-0" />
              <p>Could not load your forge connections.</p>
            </div>
          )}

          {/* 01 PROVIDER */}
          {choices.length > 0 && (
            <section>
              <SectionHeader
                num="01"
                label="provider"
                state={stepProvider}
                summary={providerChoice ? providerChoice.label : undefined}
                onChange={
                  providerChoice
                    ? () => {
                      setProviderChoice(null)
                      setRepo(null)
                      setBranch('')
                    }
                    : undefined
                }
              />
              {stepProvider === 'active' && (
                <ProviderPicker
                  choices={choices}
                  selected={providerChoice}
                  onSelect={(c) => {
                    setProviderChoice(c)
                    setRepo(null)
                    setBranch('')
                  }}
                />
              )}
            </section>
          )}

          {/* 02 REPO */}
          {providerChoice && (
            <section>
              <SectionHeader
                num="02"
                label="repo"
                state={stepRepo}
                summary={repo ? repo.full_name : undefined}
                onChange={
                  repo
                    ? () => {
                      setRepo(null)
                      setRepoOrigin('listing')
                      setBranch('')
                    }
                    : undefined
                }
              />
              {stepRepo === 'active' && (
                <RepoPicker
                  provider={providerChoice.provider}
                  installationId={providerChoice.installation_id}
                  selected={repo}
                  onSelect={(r, origin) => {
                    setRepo(r)
                    setRepoOrigin(origin)
                    setBranch('')
                  }}
                />
              )}
              {readOnly && repo && (
                <p className="mt-2 flex items-start gap-2 rounded-sm border border-amber-500/30 bg-amber-500/5 px-3 py-2 text-xs text-foreground/80">
                  <Lock className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-500 dark:text-amber-400" />
                  <span>
                    Read-only:{' '}
                    {providerChoice.provider === 'github' && repoOrigin === 'link'
                      ? `the GitHub App is not installed on ${repo.full_name.split('/')[0]}. `
                      : 'your connection can read this repository but not write to it. '}
                    AI Council can analyse it; pushing, opening pull requests and commenting there
                    are not available.
                  </span>
                </p>
              )}
            </section>
          )}

          {/* 03 BRANCH */}
          {providerChoice && repo && (
            <section>
              <SectionHeader
                num="03"
                label="branch"
                state={stepBranch}
                summary={branch || undefined}
                onChange={
                  branch
                    ? () => setBranch('')
                    : undefined
                }
              />
              {stepBranch !== 'done' && (
                <BranchPicker
                  provider={providerChoice.provider}
                  repo={repo}
                  selectedBranch={branch}
                  onSelect={setBranch}
                />
              )}
            </section>
          )}

          {/* Live preview block */}
          {canConfirm && providerChoice && repo && (
            <section className="border-t border-border/60 pt-4">
              <div className="font-mono text-[10px] uppercase tracking-[0.22em] text-muted-foreground/60 mb-2">
                · staged
              </div>
              <pre className="rounded-sm border border-border/60 bg-muted/20 p-3 text-xs font-mono leading-relaxed overflow-x-auto">
{`forge.${providerChoice.provider} "${repo.full_name}" {
  canonical_url = "${repo.canonical_url}"
  branch        = "${branch}"${providerChoice.installation_id ? `\n  installation  = "${providerChoice.installation_id}"` : ''}${readOnly ? '\n  access        = "read-only"' : ''}
}`}
              </pre>
            </section>
          )}
        </div>

        {/* Footer */}
        <div className="flex items-center justify-between gap-2 border-t border-border/60 bg-muted/20 px-6 py-3">
          <span className="font-mono text-[10px] uppercase tracking-[0.22em] text-muted-foreground/50">
            ai council · forge · import
          </span>
          <div className="flex items-center gap-2">
            <Button
              variant="ghost"
              size="sm"
              onClick={() => onOpenChange(false)}
              className="font-mono text-[11px] uppercase tracking-[0.18em]"
            >
              cancel
            </Button>
            <Button
              size="sm"
              disabled={!canConfirm}
              onClick={handleConfirm}
              className="font-mono text-[11px] uppercase tracking-[0.18em]"
            >
              stage selection →
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  )
}
