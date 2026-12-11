import { GrantName, PermissionNote } from '@/components/common/PermissionNote'
import { grantLabel } from '@/features/admin/roles/catalog'
import { useState } from 'react'
import { CheckCircle2, ExternalLink, Loader2, Ticket } from 'lucide-react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { LogOutput } from '@/components/common/LogOutput'
import { usePermissions } from '@/features/auth/hooks/use-permissions'
import {
  useDeleteTicketCredentials,
  useSetTicketCredentials,
  useTestTicketConnection,
  useTicketCredentials,
  type TestTicketResult,
} from '../api/use-ticket-credentials'
import type { TicketProviderSpec } from '../api/ticket-providers'
import { NamedTrackers } from './NamedTrackers'
import { StatusPill } from './ticket-presentation'
import { EnterpriseHint } from '@/features/editions/EnterpriseHint'

// Every sentence names the credential with the tracker's own word (`keyNoun`): a GitHub
// section that said "key" is how a GitHub App's client secret got saved as the token.
const capitalised = (word: string) => word.charAt(0).toUpperCase() + word.slice(1)

function readableError(err: unknown, fallback: string, spec: TicketProviderSpec): string {
  const status = (err as { response?: { status?: number } })?.response?.status
  const detail =
    (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail
  if (status === 400) return detail ?? `The ${spec.addressLabel} or the ${spec.keyNoun} is invalid.`
  if (status === 403) return 'You do not have permission to change this.'
  if (status === 412) {
    return (
      detail ??
      'AI Council encryption keys are not configured. Ask your operator to set AI_COUNCIL_TOKEN_ENCRYPTION_KEYS.'
    )
  }
  if (status === 422) return `Enter both the ${spec.addressLabel} and the ${spec.keyLabel}.`
  if (status === 503) return 'The ticketing service is unavailable right now. Try again.'
  return detail ?? fallback
}

// The probe never raises for a bad key — it returns the TicketSourceStatus
// vocabulary with a self-contained operator sentence. Green only for OK.
function TestResult({ result, spec }: { result: TestTicketResult; spec: TicketProviderSpec }) {
  const cls = result.operational
    ? 'border-emerald-500/40 bg-emerald-500/10'
    : result.status === 'NO_CREDENTIAL'
      ? 'border-amber-500/40 bg-amber-500/10'
      : 'border-destructive/40 bg-destructive/10'
  return (
    <div className={`space-y-2 rounded-md border p-3 ${cls}`}>
      <div className="flex items-center gap-2">
        <StatusPill
          tone={{
            label: result.operational ? 'Operational' : result.status,
            cls: result.operational
              ? 'bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300'
              : result.status === 'NO_CREDENTIAL'
                ? 'bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300'
                : 'bg-red-100 text-red-800 dark:bg-red-950 dark:text-red-300',
          }}
        />
        {result.operational && (
          <span className="text-xs text-muted-foreground">
            {spec.displayName} accepts your {spec.keyNoun}.
          </span>
        )}
      </div>
      {/* The message is the source's own diagnosis + fix — render it verbatim. */}
      {result.message && (
        <LogOutput tone="inherit" label="Connection diagnosis" className="max-h-40 opacity-90">
          {result.message}
        </LogOutput>
      )}
    </div>
  )
}

// One labelled input of the credential form.
function FormField({
  id,
  label,
  hint,
  ...input
}: { id: string; label: string; hint?: string } & React.ComponentProps<typeof Input>) {
  return (
    <div className="space-y-1">
      <Label htmlFor={id}>{label}</Label>
      <Input id={id} autoComplete="off" spellCheck={false} {...input} />
      {hint && <p className="text-xs text-muted-foreground">{hint}</p>}
    </div>
  )
}

interface CredentialDraft {
  baseUrl: string
  account: string
  apiKey: string
}

// The address, the account where the tracker asks for one (Jira Cloud's email), and the secret.
function CredentialFields(props: {
  spec: TicketProviderSpec
  draft: CredentialDraft
  onChange: (draft: CredentialDraft) => void
  hasKey: boolean
  disabled: boolean
}) {
  const { spec, draft, onChange, hasKey, disabled } = props
  const set = (field: keyof CredentialDraft) => (e: React.ChangeEvent<HTMLInputElement>) =>
    onChange({ ...draft, [field]: e.target.value })
  return (
    <>
      <FormField id={`${spec.key}-base-url`} label={spec.addressLabel} hint={spec.addressHint}
        value={draft.baseUrl} onChange={set('baseUrl')} placeholder={spec.addressPlaceholder} disabled={disabled} />
      {spec.account && (
        <FormField id={`${spec.key}-account`} label={spec.account.label} hint={spec.account.hint}
          value={draft.account} onChange={set('account')} placeholder={spec.account.placeholder} disabled={disabled} />
      )}
      {/* A text field beside a password field reads to the browser as a sign-in form, and `off`
          does not stop it filling the Council login in; Chrome never fills a saved password into
          a `new-password` field (app/secret-fields.guard.test.ts). */}
      <FormField id={`${spec.key}-api-key`} label={spec.keyLabel} type="password" value={draft.apiKey}
        autoComplete="new-password" onChange={set('apiKey')} disabled={disabled}
        placeholder={hasKey ? '•••••••• (re-enter to change)' : 'Never shown again after saving'} />
    </>
  )
}

const emptyDraft = (spec: TicketProviderSpec): CredentialDraft => ({
  baseUrl: spec.defaultBaseUrl,
  account: '',
  apiKey: '',
})

// One tracker's key: the form while there is none (or while it is being replaced), the
// stored address and a Test button once there is. Every tracker in the provider list gets
// one; the words come from its entry there.
function TrackerCredentialSection({ spec, canEdit }: { spec: TicketProviderSpec; canEdit: boolean }) {
  const creds = useTicketCredentials(spec.key)
  const setCreds = useSetTicketCredentials(spec.key)
  const deleteCreds = useDeleteTicketCredentials(spec.key)
  const testConn = useTestTicketConnection(spec.key)

  // A tracker with one public address starts filled in with it; the person changes it only
  // for a self-hosted instance (GitHub Enterprise).
  const [draft, setDraft] = useState(() => emptyDraft(spec))
  const [editing, setEditing] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)

  const data = creds.data
  const configured = Boolean(data?.configured)
  const showForm = !configured || editing

  const handleSave = async () => {
    try {
      await setCreds.mutateAsync({
        base_url: draft.baseUrl.trim(), account: draft.account.trim(), api_key: draft.apiKey.trim(),
      })
      toast.success(`${spec.displayName} ${spec.keyNoun} saved.`)
      setDraft({ ...draft, apiKey: '' })
      setEditing(false)
    } catch (err) {
      toast.error(readableError(err, `Could not save the ${spec.keyNoun}.`, spec))
    }
  }

  const handleDelete = async () => {
    try {
      await deleteCreds.mutateAsync()
      toast.success(`${spec.displayName} ${spec.keyNoun} removed.`)
      setConfirmDelete(false)
      setDraft(emptyDraft(spec))
    } catch (err) {
      toast.error(readableError(err, `Could not remove the ${spec.keyNoun}.`, spec))
    }
  }

  return (
    <section className="rounded-lg border p-4" aria-labelledby={`${spec.key}-heading`}>
      <h2 id={`${spec.key}-heading`} className="text-lg font-medium">
        {spec.displayName}
      </h2>
      <p className="mt-1 text-sm text-muted-foreground">
        {spec.keyHint} The {spec.keyNoun} is stored encrypted and never shown again after saving.
      </p>
      {spec.keyPage && (
        <a
          href={spec.keyPage.url}
          target="_blank"
          rel="noopener noreferrer"
          className="mt-2 inline-flex items-center gap-1.5 text-sm font-medium text-primary underline-offset-4 hover:underline"
        >
          <ExternalLink className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          {spec.keyPage.label}
        </a>
      )}

      {creds.isLoading ? (
        <div className="mt-4 flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" /> Loading…
        </div>
      ) : showForm ? (
        <div className="mt-4 space-y-4">
          <CredentialFields spec={spec} draft={draft} onChange={setDraft}
            hasKey={Boolean(data?.has_key)} disabled={!canEdit} />
          <div className="flex gap-2">
            <Button
              onClick={handleSave}
              disabled={!canEdit || !draft.baseUrl.trim() || !draft.apiKey.trim() || setCreds.isPending}
            >
              {setCreds.isPending && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
              {configured ? `Update ${spec.keyNoun}` : `Save ${spec.keyNoun}`}
            </Button>
            {configured && (
              <Button variant="ghost" onClick={() => setEditing(false)}>
                Cancel
              </Button>
            )}
          </div>
        </div>
      ) : (
        <div className="mt-4 space-y-3">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600" />
            <code className="break-all text-xs">{data?.base_url}</code>
            {data?.account && <span className="break-all text-xs text-muted-foreground">as {data.account}</span>}
            <StatusPill
              tone={
                data?.has_key
                  ? {
                      label: `${capitalised(spec.keyNoun)} set`,
                      cls: 'bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300',
                    }
                  : {
                      label: `No ${spec.keyNoun}`,
                      cls: 'bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300',
                    }
              }
            />
          </div>
          <div className="flex flex-wrap gap-2">
            <Button
              variant="outline"
              onClick={() => testConn.mutate()}
              disabled={testConn.isPending}
            >
              {testConn.isPending && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
              Test connection
            </Button>
            {canEdit && (
              <>
                <Button
                  variant="ghost"
                  onClick={() => {
                    setDraft({ baseUrl: data?.base_url || spec.defaultBaseUrl, account: data?.account ?? '', apiKey: '' })
                    setEditing(true)
                  }}
                >
                  Update
                </Button>
                <Button
                  variant="ghost"
                  className="text-red-600"
                  onClick={() => setConfirmDelete(true)}
                >
                  Remove
                </Button>
              </>
            )}
          </div>
          {testConn.data && <TestResult result={testConn.data} spec={spec} />}
        </div>
      )}

      <ConfirmDialog
        open={confirmDelete}
        onOpenChange={setConfirmDelete}
        tone="destructive"
        title={`Remove your ${spec.displayName} ${spec.keyNoun}?`}
        description={`Ticket sources that poll ${spec.displayName} under this ${spec.keyNoun} stop syncing until you add one again. Tickets already in the knowledge base stay.`}
        confirmLabel="Remove"
        onConfirm={handleDelete}
        isPending={deleteCreds.isPending}
      />
    </section>
  )
}

function TicketSourcesHeader() {
  return (
    <div>
      <div className="flex items-center gap-2">
        <Ticket className="h-5 w-5" />
        <h1 className="text-2xl font-semibold">Ticket Sources</h1>
      </div>
      <p className="mt-1 text-muted-foreground">
        Connect the trackers whose tickets your projects read. Each connection uses your own
        credentials, so access stays under your account; a project&apos;s ticket poll runs
        under the credentials of whoever bound it.
      </p>
    </div>
  )
}

export default function TicketSourcesSettingsPage() {
  const { can } = usePermissions()
  // The gateway's own area for ticketing credentials (`ticket_credentials.py`).
  // This page used to ask `document_sources` — the key the credentials borrowed
  // before ticketing got its own — long after the gateway stopped reading it.
  const canView = can('settings', 'ticket_sources', 'view')
  const canEdit = can('settings', 'ticket_sources', 'edit')

  if (!canView) {
    return (
      <div className="mx-auto max-w-3xl space-y-4 p-6">
        <h1 className="text-2xl font-semibold">Ticket Sources</h1>
        <PermissionNote testId="ticket-sources-denied">
          Your ticket-system connections are not shown. Seeing them needs{' '}
          <GrantName>{grantLabel('settings', 'ticket_sources', 'view')}</GrantName>.
        </PermissionNote>
      </div>
    )
  }

  return (
    <div className="mx-auto max-w-3xl space-y-6 p-6">
      <TicketSourcesHeader />

      {!canEdit && (
        <PermissionNote>
          Connecting, replacing or removing a tracker&apos;s credentials needs{' '}
          <GrantName>{grantLabel('settings', 'ticket_sources', 'edit')}</GrantName>.
        </PermissionNote>
      )}

      <NamedTrackers>
        {(spec) => <TrackerCredentialSection spec={spec} canEdit={canEdit} />}
      </NamedTrackers>
      <EnterpriseHint place="ticket-sources" />
    </div>
  )
}
