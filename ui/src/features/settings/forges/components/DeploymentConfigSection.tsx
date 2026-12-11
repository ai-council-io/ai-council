import { useId, useState } from 'react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import {
  useDeleteSystemConfig,
  useSetSystemConfig,
  type SystemConfigEntry,
} from '@/features/admin/system-config/api/use-system-config'
import {
  FORGE_PROVIDERS_STATUS_QUERY_KEY,
  GITHUB_APP_INSTALLATIONS_QUERY_KEY,
  useForgeProvidersStatus,
  useTestForgeConnection,
  type TestConnectionResult,
} from '../api/use-forges'
import { GitHubAppInstallations } from './GitHubAppInstallations'
import { readableError } from '../lib/readable-error'
import { KeyValue, MonoValue } from './key-value'
import type { ForgeProvider } from '@/types/api'

// Deployment-wide forge config, admin-only, rendered inside the GitHub
// section of Settings → Git Forges. It used to be its own page at
// /admin/forge-providers; an admin who saw "GitHub · NOT CONFIGURED" there
// had to leave the screen showing the problem in order to fix it.
//
// GitHub ONLY. Its App installation model has no per-user application, so its
// config genuinely belongs to the deployment. A forge connected by a per-user
// application keeps that application and its instance on the person's own
// credential row (ADR-041, migration 044), which is why this component takes
// no provider.

// Plaintext value cap mirrors the api-gateway Pydantic schema (16 KB).
const MAX_VALUE_BYTES = 16 * 1024

// Mirrors SUPPORTED_SYSTEM_CONFIG_KEYS in state-service's servicer — the
// allowlist is the contract the API enforces. No per-user forge has a key
// here: migrations 038 and 044 moved the client_id/secret pair and the
// instance base_url onto the per-user forge_credential row and deleted the
// global ones, so writing them here would change nothing anything reads.
//
// No slug key: GitHub names the App's slug and page itself (`GET /app`, signed with the
// App ID and key), and GitHub's App page shows no field called "slug" — the one the page
// used to ask for received the App's client secret (2026-09-28).
export const FORGE_CONFIG_KEY = {
  GH_APP_ID: 'forge.github.app_id',
  GH_PEM: 'forge.github.app_private_key_pem',
} as const

type ConfigKey = (typeof FORGE_CONFIG_KEY)[keyof typeof FORGE_CONFIG_KEY]

export type ConfigEntriesByKey = Record<string, SystemConfigEntry | undefined>

// Configured means every key is set — the runtime semantics are "this
// provider works or it doesn't", so partial config must not count.
// Not exported: the only caller is this file. Exporting a plain function from a
// component module also costs the file its fast-refresh boundary.
function isGithubDeploymentConfigured(byKey: ConfigEntriesByKey): boolean {
  return Boolean(byKey[FORGE_CONFIG_KEY.GH_APP_ID] && byKey[FORGE_CONFIG_KEY.GH_PEM])
}

function formatRelative(iso: string | null): string {
  if (!iso) return '—'
  const d = new Date(iso)
  return d.toLocaleString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}

function StatusDot({ active }: { active: boolean }) {
  return (
    <span
      className={
        active
          ? 'text-emerald-500 dark:text-emerald-400'
          : 'text-muted-foreground/40'
      }
      aria-hidden="true"
    >
      ●
    </span>
  )
}

interface FieldRowProps {
  label: string
  configKey: ConfigKey
  entry: SystemConfigEntry | undefined
  multiline?: boolean
  placeholder?: string
}

// One field, in one of two modes decided by the SERVER:
//
//   entry.value present → a non-secret (address / public identifier). The
//     input holds what is actually stored, so the admin can read and correct
//     it instead of typing blind next to a "configured" badge.
//   entry.value null    → a credential. Never shown; entering a new value
//     replaces it. The placeholder carries that meaning, not the button.
//
// Either way the verb is `save`. The page previously flipped the label to
// `rotate` once a key was set, which read as a second, different action for
// what is one upsert.
function FieldRow({
  label,
  configKey,
  entry,
  multiline = false,
  placeholder,
}: FieldRowProps) {
  const inputId = useId()
  const storedValue = entry?.value ?? null
  const writeOnly = storedValue === null
  const [value, setValue] = useState(storedValue ?? '')
  const [confirmClearOpen, setConfirmClearOpen] = useState(false)
  // The provider status (which gates the install button) is derived from these keys.
  // Another App ID or key is another App: its status and its installations are read again.
  const set = useSetSystemConfig({
    alsoInvalidate: [FORGE_PROVIDERS_STATUS_QUERY_KEY, GITHUB_APP_INSTALLATIONS_QUERY_KEY],
  })
  const del = useDeleteSystemConfig({
    alsoInvalidate: [FORGE_PROVIDERS_STATUS_QUERY_KEY, GITHUB_APP_INSTALLATIONS_QUERY_KEY],
  })

  const configured = Boolean(entry)
  const tooLong = new TextEncoder().encode(value).length > MAX_VALUE_BYTES
  // A visible field with an unchanged value has nothing to submit; a
  // write-only one only needs to be non-empty.
  const dirty = writeOnly ? value.length > 0 : value !== (storedValue ?? '')
  const canSubmit = value.length > 0 && dirty && !tooLong && !set.isPending

  const handleSave = () => {
    set.mutate(
      { key: configKey, value },
      {
        onSuccess: () => {
          toast.success(`Saved ${configKey}`)
          // A write-only field must not keep the secret on screen after the
          // write; a visible one keeps showing what is now stored.
          if (writeOnly) setValue('')
        },
        onError: (err) =>
          toast.error(readableError(err, `Failed to save ${configKey}`)),
      },
    )
  }

  const handleClear = () => {
    del.mutate(
      { key: configKey },
      {
        onSuccess: (data) => {
          if (data.deleted) toast.success(`Cleared ${configKey}`)
          else toast.info('Nothing to clear — key was already empty')
          setConfirmClearOpen(false)
        },
        onError: (err) => {
          toast.error(readableError(err, `Failed to clear ${configKey}`))
          setConfirmClearOpen(false)
        },
      },
    )
  }

  return (
    <div className="grid gap-2.5">
      <div className="flex items-baseline justify-between gap-4">
        <Label
          htmlFor={inputId}
          className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/80"
        >
          {label}
        </Label>
        <span
          className="flex items-center gap-2 font-mono text-[10px] uppercase tracking-[0.18em]"
          aria-label={`${label} status`}
        >
          <StatusDot active={configured} />
          <span className={configured ? 'text-foreground' : 'text-muted-foreground/60'}>
            {configured ? 'configured' : 'not set'}
          </span>
        </span>
      </div>

      {multiline ? (
        <Textarea
          id={inputId}
          value={value}
          onChange={(e) => setValue(e.target.value)}
          placeholder={placeholder}
          spellCheck={false}
          rows={8}
          className="font-mono text-xs"
        />
      ) : (
        <Input
          id={inputId}
          value={value}
          onChange={(e) => setValue(e.target.value)}
          placeholder={placeholder}
          autoComplete="off"
          spellCheck={false}
          type="text"
        />
      )}

      {tooLong && (
        <p className="text-xs text-destructive">Value too large (max 16 KB).</p>
      )}

      {writeOnly && configured && (
        <p className="text-xs leading-relaxed text-muted-foreground">
          Stored value is hidden. Entering a new one replaces it.
        </p>
      )}

      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 pt-1">
        <Button
          size="sm"
          onClick={handleSave}
          disabled={!canSubmit}
          className="font-mono text-[11px] uppercase tracking-[0.18em]"
        >
          save →
        </Button>

        {configured && (
          <Button
            variant="ghost"
            size="sm"
            onClick={() => setConfirmClearOpen(true)}
            disabled={del.isPending}
            className="font-mono text-[11px] uppercase tracking-[0.18em] text-muted-foreground hover:text-destructive"
          >
            clear
          </Button>
        )}

        {entry?.updated_at && (
          <span className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70">
            last set {formatRelative(entry.updated_at)}
            {entry.updated_by ? (
              <>
                {' '}
                · by <code className="text-foreground/80">{entry.updated_by}</code>
              </>
            ) : null}
          </span>
        )}
      </div>

      <ConfirmDialog
        open={confirmClearOpen}
        onOpenChange={setConfirmClearOpen}
        tone="destructive"
        title={`Clear ${configKey}?`}
        description={
          <>
            The value will be removed from the encrypted config store. Existing
            sessions that have not refreshed yet may continue to work for up to
            60 seconds (TTL cache); new requests will fail until you set a
            replacement.
          </>
        }
        confirmLabel="Clear"
        isPending={del.isPending}
        onConfirm={handleClear}
      />
    </div>
  )
}

// Dry-run connection test (T1.11.c.iii). Disabled until every field of the
// provider is set — a half-configured provider can't authenticate. The result
// renders inline, matching the page's status-dot vocabulary.
function ProviderTestButton({
  provider,
  configured,
}: {
  provider: ForgeProvider
  configured: boolean
}) {
  const test = useTestForgeConnection()
  const [result, setResult] = useState<TestConnectionResult | null>(null)

  const handleTest = () => {
    setResult(null)
    test.mutate(
      { provider },
      {
        onSuccess: (data) => setResult(data),
        onError: (err) =>
          setResult({
            ok: false,
            error_message: readableError(err, 'Connection test failed.'),
          }),
      },
    )
  }

  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2 pt-2">
      <Button
        size="sm"
        variant="outline"
        onClick={handleTest}
        disabled={!configured || test.isPending}
        className="font-mono text-[11px] uppercase tracking-[0.18em]"
      >
        {test.isPending ? 'testing…' : 'test connection →'}
      </Button>

      {!configured && (
        <span className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/60">
          configure all fields first
        </span>
      )}

      {result && (
        <span
          role="status"
          className={`flex min-w-0 items-start gap-2 font-mono text-[11px] tracking-[0.04em] ${
            result.ok
              ? 'text-emerald-600 dark:text-emerald-400'
              : 'text-destructive'
          }`}
        >
          <span aria-hidden="true">{result.ok ? '✓' : '✗'}</span>
          {/* The failure text carries the forge URL and the exception — it has
              to break mid-token, or it widens this row past the card. */}
          <span className="min-w-0 wrap-anywhere">
            {result.ok ? 'connection ok' : result.error_message}
          </span>
        </span>
      )}
    </div>
  )
}

// The site part of the callback address, for GitHub's required Homepage URL. Empty when
// the gateway has no public origin configured and the callback is a bare path.
function originOf(url: string): string {
  try {
    return new URL(url).origin
  } catch {
    return ''
  }
}

export function GitHubAppSection({ byKey }: { byKey: ConfigEntriesByKey }) {
  const configured = isGithubDeploymentConfigured(byKey)
  const status = useForgeProvidersStatus()
  const callback =
    status.data?.providers.find((p) => p.provider === 'github')?.callback_url ?? ''
  const homepage = originOf(callback)

  // Rendered ABOVE the installations on purpose: you cannot install an App
  // that does not exist yet, so the section reads in the order it is set up —
  // register the App with these addresses, then bring back its ID and key.
  return (
    <div className="mt-5 ml-10 border-l border-border/50 pl-5">
      <div className="mb-2 flex items-baseline gap-3 font-mono text-[10px] uppercase tracking-[0.22em] text-muted-foreground/60">
        <span>app</span>
        <span className="text-muted-foreground/30">·</span>
        <span>admin only</span>
      </div>

      <p className="mb-2 max-w-xl text-sm leading-relaxed text-muted-foreground">
        The GitHub App this AI Council installs on your behalf. One per
        deployment: GitHub has no per-user application, so this forge config
        is not personal.
      </p>
      <p className="mb-3 max-w-xl text-sm leading-relaxed text-muted-foreground">
        Register it on GitHub (Settings → Developer settings → GitHub Apps → New
        GitHub App) with these addresses. The Setup URL is what brings an
        installation back to AI Council: without it GitHub installs the App and
        AI Council never hears of it.
      </p>
      <div className="mb-3 grid gap-2.5">
        <KeyValue
          k="homepage url"
          labelClassName="w-28"
          v={<MonoValue testId="github-app-homepage-url">{homepage || '—'}</MonoValue>}
        />
        <KeyValue
          k="callback url"
          labelClassName="w-28"
          v={<MonoValue testId="github-app-callback-url">{callback || '—'}</MonoValue>}
        />
        <KeyValue
          k="setup url"
          labelClassName="w-28"
          v={
            <>
              <MonoValue testId="github-app-setup-url">{callback || '—'}</MonoValue>
              <span className="mt-0.5 block text-xs text-muted-foreground">
                and tick “Redirect on update”
              </span>
            </>
          }
        />
      </div>
      <p className="mb-5 max-w-xl text-sm leading-relaxed text-muted-foreground">
        Leave “Request user authorization (OAuth) during installation” unticked
        and untick Webhook → Active: AI Council uses neither.
      </p>
      <p className="mb-5 max-w-xl text-sm leading-relaxed text-muted-foreground">
        Both come from your App&apos;s page on GitHub (Settings → Developer
        settings → GitHub Apps → your App): the App ID at the top of General,
        and a key from Private keys → Generate a private key — paste the whole
        downloaded .pem file. The client ID and client secret are not needed.
      </p>

      <div className="space-y-8">
        <FieldRow
          label="app id"
          configKey={FORGE_CONFIG_KEY.GH_APP_ID}
          entry={byKey[FORGE_CONFIG_KEY.GH_APP_ID]}
          placeholder="123456"
        />
        <FieldRow
          label="private key (pem)"
          configKey={FORGE_CONFIG_KEY.GH_PEM}
          entry={byKey[FORGE_CONFIG_KEY.GH_PEM]}
          placeholder="-----BEGIN RSA PRIVATE KEY-----"
          multiline
        />
      </div>

      <ProviderTestButton provider="github" configured={configured} />

      {/* Only an App that exists can have installations — and only it can be asked. */}
      {configured && <GitHubAppInstallations />}
    </div>
  )
}
