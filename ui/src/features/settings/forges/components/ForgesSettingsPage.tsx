import { useEffect, useState } from 'react'
import { useSearchParams } from 'react-router'
import { Plus } from 'lucide-react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { useAuth } from '@/features/auth/hooks/use-auth'
import { useSystemConfigEntries } from '@/features/admin/system-config/api/use-system-config'
import {
  useDisconnectForge,
  useForgeConnections,
  useForgeProvidersStatus,
} from '../api/use-forges'
import {
  GitHubAppSection,
  type ConfigEntriesByKey,
} from './DeploymentConfigSection'
import type { ForgeConnection, ForgeProvider } from '@/types/api'
import { SectionIndex, StatusDot } from './forge-row-parts'
import { formatConnectedAt, startConnect } from '../lib/forge-connection'
import { ForgesManifestHeader, ForgesUnknown } from './ForgesManifestHeader'
import { useUiExtension, type ForgeCard } from '@/app/extension'
import { EnterpriseHint } from '@/features/editions/EnterpriseHint'

const NO_FORGE_CARDS: ForgeCard[] = []

// OAuth callback failure codes redirect to /settings/forges?forge_error=<code>.
// Map each to a friendly, actionable line.
const FORGE_ERROR_MESSAGES = new Map([
  ['state_invalid', 'That sign-in link expired or was already used. Start the connection again.'],
  ['missing_params', "The forge sign-in didn't return the expected response. Try again."],
  ['forge_internal_address', 'Edit the forge address below. For a trusted internal forge, ask your administrator to check AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL.'],
  ['forge_metadata_address', 'Cloud metadata endpoints cannot be used. Edit the forge address below.'],
  ['forge_invalid_address', 'The forge web or API address was refused. Check the address in the connection settings below.'],
  ['forge_dns_temporary', 'The DNS resolver could not answer. Wait a moment, then start the connection again.'],
  ['forge_dns_name', 'The forge name could not be resolved. Check the saved address and DNS.'],
  ['forge_proxy', 'The forge proxy could not establish a connection. Ask your administrator to check its configuration.'],
  ['forge_tls', "The forge TLS connection failed. Ask your administrator to check the certificate and the server's trust settings."],
  ['forge_reauth_required', 'This authorization is no longer valid. Reconnect your forge account.'],
  ['forge_oauth_client', 'Check the OAuth application credentials below and connect again.'],
  ['forge_token_response', 'The forge returned an invalid OAuth token response. Check the OAuth application below.'],
  ['provider_unavailable', 'The forge is unreachable right now. Start the connection again shortly.'],
])

// --------------------------------------------------------------------------- #
// GitHub row (installations)                                                  #
// --------------------------------------------------------------------------- #

interface GitHubRowProps {
  connections: ForgeConnection[]
  isPending: boolean
  // T1.11.d: forge-service's word on whether the App (its ID and key) is
  // configured — refetched when those keys are written (DeploymentConfigSection).
  providerConfigured: boolean
  deploymentConfig: ConfigEntriesByKey | null
  onDisconnect: (args: { provider: 'github'; installation_id: string }) => void
}

function GitHubRow({
  connections,
  isPending,
  providerConfigured,
  deploymentConfig,
  onDisconnect,
}: GitHubRowProps) {
  const [pending, setPending] = useState<string | null>(null)
  const hasAny = connections.length > 0

  return (
    <section className="border-t border-border/60 pt-6">
      <div className="flex items-start justify-between gap-6 flex-wrap">
        <div className="space-y-3 min-w-0">
          <div className="flex items-center gap-3">
            <SectionIndex num="01" label="GitHub" />
            <span className="font-mono text-[10px] uppercase tracking-[0.22em] text-muted-foreground/70">
              · App · per-install scope
            </span>
          </div>
          <p className="text-sm text-muted-foreground max-w-xl leading-relaxed">
            Fine-grained App installations. One per account or organisation
            AI Council should work with.
          </p>
        </div>

        <div className="flex items-center gap-4 pt-1">
          <div className="flex items-center gap-2 text-xs font-mono uppercase tracking-[0.18em]">
            <StatusDot active={hasAny} />
            <span className={hasAny ? 'text-foreground' : 'text-muted-foreground'}>
              {hasAny
                ? `${connections.length} ${connections.length === 1 ? 'install' : 'installs'}`
                : 'not installed'}
            </span>
          </div>
          <Button
            size="sm"
            variant={hasAny ? 'outline' : 'default'}
            onClick={() => startConnect('github')}
            disabled={!providerConfigured}
            className="font-mono text-[11px] uppercase tracking-[0.18em]"
            title={
              providerConfigured
                ? undefined
                : 'Provider not configured — contact your AI Council admin'
            }
          >
            <Plus className="h-3 w-3 mr-1" />
            {providerConfigured ? (hasAny ? 'add' : 'install →') : 'not configured'}
          </Button>
        </div>
      </div>

      {/* App → installations: the order a forge is set up in. */}
      {deploymentConfig && <GitHubAppSection byKey={deploymentConfig} />}

      {hasAny && (
        // A table of installations: below its natural width it scrolls inside this box rather
        // than pushing "since · remove" past a phone's edge.
        <div className="relative mt-5 overflow-x-auto border-l border-border/50 pl-3 sm:ml-10 sm:pl-5">
          <div className="mb-4 font-mono text-[10px] uppercase tracking-[0.22em] text-muted-foreground/60">
            your installations
          </div>
          <div className="grid min-w-[22rem] grid-cols-[auto_1fr_auto_auto] gap-x-6 gap-y-1.5 items-baseline text-sm">
            <div className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70">
              install
            </div>
            <div className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70">
              id
            </div>
            <div className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70">
              repos
            </div>
            <div className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70 text-right">
              since
            </div>

            {connections.map((conn, idx) => (
              <div key={conn.installation_id} className="contents group">
                <div className="font-mono text-xs text-muted-foreground tabular-nums py-2">
                  {String(idx + 1).padStart(2, '0')}
                </div>
                <div className="py-2">
                  <code className="font-mono text-sm text-foreground/90">
                    {conn.installation_id}
                  </code>
                </div>
                <div className="font-mono text-sm tabular-nums text-foreground py-2">
                  {conn.repos_count}
                </div>
                <div className="flex items-center justify-end gap-3 py-1.5">
                  <span className="font-mono text-xs text-muted-foreground tabular-nums">
                    {formatConnectedAt(conn.connected_at)}
                  </span>
                  <Button
                    variant="ghost"
                    size="sm"
                    className="h-7 px-2 font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70 hover:text-destructive"
                    onClick={() => setPending(conn.installation_id)}
                    disabled={isPending}
                  >
                    remove
                  </Button>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      <ConfirmDialog
        open={pending !== null}
        onOpenChange={(open) => {
          if (!open) setPending(null)
        }}
        tone="destructive"
        title="Remove GitHub installation?"
        description="AI Council stops tracking repos under this installation. The App stays installed at GitHub — uninstall it there to fully revoke access."
        itemHint="Installation ID"
        itemName={pending ?? undefined}
        confirmLabel="Remove"
        isPending={isPending}
        onConfirm={() => {
          if (pending) {
            onDisconnect({ provider: 'github', installation_id: pending })
            setPending(null)
          }
        }}
      />
    </section>
  )
}

// --------------------------------------------------------------------------- #
// Page                                                                        #
// --------------------------------------------------------------------------- #

// OAuth callback failures bounce back to /settings/forges?forge_error=<code>. Surface a friendly
// toast, then strip the param (replace history) so a reload doesn't re-toast the same failure.
function useForgeErrorToast() {
  const [searchParams, setSearchParams] = useSearchParams()
  const forgeError = searchParams.get('forge_error')
  useEffect(() => {
    if (!forgeError) return
    toast.error(FORGE_ERROR_MESSAGES.get(forgeError) ?? 'Connecting to the forge failed. Try again.')
    const next = new URLSearchParams(searchParams)
    next.delete('forge_error')
    setSearchParams(next, { replace: true })
  }, [forgeError, searchParams, setSearchParams])
}

/** The page's footer colophon: editorial detail. */
function ForgesColophon() {
  return (
    <footer className="mt-16 border-t border-border/40 pt-4 flex items-center justify-between">
      <span className="font-mono text-[10px] uppercase tracking-[0.22em] text-muted-foreground/50">
        ai council · git · forges
      </span>
      <span className="font-mono text-[10px] uppercase tracking-[0.22em] text-muted-foreground/50">
        encrypted · row-locked · short-lived
      </span>
    </footer>
  )
}

export default function ForgesSettingsPage() {
  const { data, isLoading, isError, refetch } = useForgeConnections()
  const status = useForgeProvidersStatus()
  const disconnect = useDisconnectForge()

  // GitHub's App config is deployment-wide: its installation model has no
  // per-user application. Rendered inline so an admin fixes "NOT CONFIGURED"
  // on the screen that reports it.
  // Every /admin/system-config route is behind require_admin — gate the
  // query, or a non-admin 403s on load.
  const { isAdmin } = useAuth()
  const systemConfig = useSystemConfigEntries({ enabled: isAdmin })
  const deploymentConfig: ConfigEntriesByKey | null = isAdmin
    ? Object.fromEntries(
        (systemConfig.data?.entries ?? []).map((e) => [e.key, e]),
      )
    : null

  useForgeErrorToast()

  const connections = data?.connections ?? []
  const githubInstalls = connections.filter((c) => c.provider === 'github')
  const { forgeCards = NO_FORGE_CARDS } = useUiExtension()

  // T1.11.d: whether each provider is set up (GitHub: its App ID and key in
  // system_config). Default to ``true`` while loading so the button
  // doesn't flicker disabled-then-enabled on the happy path.
  const statusByProvider = new Map<string, boolean>(
    (status.data?.providers ?? []).map((p) => [p.provider, p.configured]),
  )
  const githubProviderConfigured = statusByProvider.get('github') ?? true
  // The forges this installation connects (ADR-230): a card only for a forge the server names.
  const named = new Set(statusByProvider.keys())
  // A forge only this build's extension draws (ADR-230), when the server names it too.
  const extraCards = forgeCards.filter((card) => named.has(card.provider))
  const extraForges = extraCards.map((card) => ({
    provider: card.provider,
    connected: connections.some((c) => c.provider === card.provider),
  }))

  const handleDisconnect = (vars: { provider: ForgeProvider; installation_id?: string }) => {
    disconnect.mutate(vars, {
      onSuccess: (data) => {
        if (data.was_connected) {
          toast.success(`Disconnected ${vars.provider}`)
        } else {
          toast.info('No active connection to disconnect')
        }
      },
      onError: () => {
        toast.error(`Failed to disconnect ${vars.provider}`)
      },
    })
  }

  if (isLoading || status.isPending) {
    return (
      <div className="flex items-center justify-center h-64">
        <LoadingSpinner />
      </div>
    )
  }

  return (
    <div className="mx-auto max-w-4xl p-8 md:p-12">
      <ForgesManifestHeader named={named} githubInstalls={githubInstalls.length} extraForges={extraForges} />

      {isError && (
        <div className="mb-8 border border-destructive/40 bg-destructive/5 p-4 rounded-sm">
          <p className="text-sm">Could not load your forge connections.</p>
          <Button
            variant="outline"
            size="sm"
            className="mt-3 font-mono text-[11px] uppercase tracking-[0.18em]"
            onClick={() => refetch()}
          >
            retry
          </Button>
        </div>
      )}

      {/* Each card self-describes its state, so there is no global "contact
          your admin" banner. */}
      <div className="space-y-10">
        {status.isError && <ForgesUnknown onRetry={() => status.refetch()} />}
        {named.has('github') && <GitHubRow
          connections={githubInstalls}
          isPending={disconnect.isPending && disconnect.variables?.provider === 'github'}
          providerConfigured={githubProviderConfigured}
          deploymentConfig={deploymentConfig}
          onDisconnect={handleDisconnect}
        />}
        {extraCards.map(({ provider, Card }) => (
          <Card
            key={provider}
            connection={connections.find((c) => c.provider === provider)}
            isPending={disconnect.isPending && disconnect.variables?.provider === provider}
            onDisconnect={handleDisconnect}
          />
        ))}
        <EnterpriseHint place="forges" />
      </div>

      <ForgesColophon />
    </div>
  )
}
