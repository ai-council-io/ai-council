import { useMemo, useState } from 'react'
import { Link as RouterLink } from 'react-router'
import { AlertTriangle, GitFork } from 'lucide-react'
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { useForgeConnections } from '@/features/settings/forges/api/use-forges'
import { useForgeLink } from '../api/use-forge-link'
import {
  ProviderPicker,
  RepoPicker,
  SectionHeader,
  type ProviderChoice,
} from './forge-pickers'
import { choicesFromConnections } from '../lib/forge-choices'
import type { ForgeRepo } from '@/types/api'

interface ConnectToForgeDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  projectId: string
}

/** Pull a human message out of an axios-style error, special-casing the
 *  409 collision the api-gateway raises when another project already owns
 *  the repo's canonical_url. */
function linkErrorMessage(err: unknown): string {
  const ax = err as { response?: { status?: number; data?: { detail?: string } } }
  const detail = ax?.response?.data?.detail
  if (ax?.response?.status === 409) {
    return detail ?? 'This repository is already linked to another project.'
  }
  return detail ?? 'Could not link the repository. Please try again.'
}

/**
 * Link a `provider=local` project to an existing forge repository so its
 * branches can be pushed and MRs opened (Tier 2). Two steps — provider then
 * repo — sharing the picker primitives with the New-Project flow.
 */
export function ConnectToForgeDialog({
  open,
  onOpenChange,
  projectId,
}: ConnectToForgeDialogProps) {
  const {
    data: connectionsData,
    isLoading: connectionsLoading,
    isError: connectionsError,
  } = useForgeConnections()

  const link = useForgeLink(projectId)

  const choices = useMemo(
    () => choicesFromConnections(connectionsData?.connections ?? []),
    [connectionsData],
  )

  const [providerChoice, setProviderChoice] = useState<ProviderChoice | null>(null)
  const [repo, setRepo] = useState<ForgeRepo | null>(null)

  // Reset on each false→true transition of `open` (render-time sentinel — no
  // transient mismatched paint, mirrors NewProjectFromForgeDialog).
  const [openSnapshot, setOpenSnapshot] = useState(open)
  if (openSnapshot !== open) {
    setOpenSnapshot(open)
    if (open) {
      setProviderChoice(null)
      setRepo(null)
      link.reset()
    }
  }

  const stepProvider: 'pending' | 'active' | 'done' = providerChoice ? 'done' : 'active'
  const stepRepo: 'pending' | 'active' | 'done' = !providerChoice
    ? 'pending'
    : repo
      ? 'done'
      : 'active'

  const canConfirm = Boolean(providerChoice && repo) && !link.isPending

  const handleConfirm = () => {
    if (!providerChoice || !repo) return
    link.mutate(
      {
        provider: providerChoice.provider,
        provider_repo_id: repo.provider_repo_id,
        canonical_url: repo.canonical_url,
        default_branch: repo.default_branch,
      },
      { onSuccess: () => onOpenChange(false) },
    )
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl gap-0 p-0 overflow-hidden">
        {/* Top hairline — sky tone signals a network/forge action. */}
        <div className="h-0.5 w-full bg-gradient-to-r from-transparent via-sky-500 to-sky-500/20" />

        <div className="px-6 pt-5 pb-4 border-b border-border/60">
          <div className="flex items-baseline gap-3">
            <span className="font-mono text-[10px] uppercase tracking-[0.22em] text-muted-foreground/60">
              project
            </span>
            <span className="text-muted-foreground/30">/</span>
            <span className="font-mono text-[10px] uppercase tracking-[0.22em] text-muted-foreground/60">
              link-forge
            </span>
          </div>
          <DialogTitle className="mt-2 text-xl font-semibold tracking-tight">
            Connect to a forge repository
          </DialogTitle>
          <DialogDescription className="mt-1 text-xs text-muted-foreground">
            Local projects can't push or open merge requests until they point at
            a forge repo. Pick the repository this project should push to.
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
                Connect a forge in Settings → Git Forges first — then come back
                to link this project.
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
                onChange={repo ? () => setRepo(null) : undefined}
              />
              {stepRepo === 'active' && (
                <RepoPicker
                  provider={providerChoice.provider}
                  installationId={providerChoice.installation_id}
                  selected={repo}
                  onSelect={setRepo}
                />
              )}
            </section>
          )}

          {/* Staged preview */}
          {providerChoice && repo && (
            <section className="border-t border-border/60 pt-4">
              <div className="font-mono text-[10px] uppercase tracking-[0.22em] text-muted-foreground/60 mb-2">
                · staged
              </div>
              <pre className="rounded-sm border border-border/60 bg-muted/20 p-3 text-xs font-mono leading-relaxed overflow-x-auto">
{`link ${providerChoice.provider} "${repo.full_name}" {
  canonical_url = "${repo.canonical_url}"
  default_branch = "${repo.default_branch}"
}`}
              </pre>
            </section>
          )}

          {/* Link error (e.g. 409 — already linked elsewhere) */}
          {link.isError && (
            <div className="flex items-start gap-2 rounded-sm border border-destructive/40 bg-destructive/5 p-3 text-sm">
              <AlertTriangle className="h-4 w-4 text-destructive mt-0.5 shrink-0" />
              <p>{linkErrorMessage(link.error)}</p>
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="flex items-center justify-between gap-2 border-t border-border/60 bg-muted/20 px-6 py-3">
          <span className="font-mono text-[10px] uppercase tracking-[0.22em] text-muted-foreground/50">
            ai council · forge · link
          </span>
          <div className="flex items-center gap-2">
            <Button
              variant="ghost"
              size="sm"
              onClick={() => onOpenChange(false)}
              disabled={link.isPending}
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
              <GitFork className="mr-1.5 h-3.5 w-3.5" />
              {link.isPending ? 'linking…' : 'link repository →'}
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  )
}
