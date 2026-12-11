import { GrantName, PermissionNote } from '@/components/common/PermissionNote'
import { grantLabel } from '@/features/admin/roles/catalog'
import { useState } from 'react'
import {
  Plus, Copy, AlertTriangle, Check, Pencil, Download, Loader2, Eye, EyeOff, Server,
} from 'lucide-react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { VmResourcesCell } from './VmResources'
import {
  useCreateVM, useDeleteVM, useRevokeVM, useSetVMHost, useUpdateToolkit, useVMs,
} from '../api/use-vms'
import { TOOLKIT_UPDATING, isToolkitFailure } from '../toolkit-status'
import { VmAccessDialog } from './VmAccessDialog'
import { usePermissions } from '@/features/auth/hooks/use-permissions'
import { useActiveCompany } from '@/features/companies/api/use-companies'
import { CompanyScopeNote } from '@/features/companies/components/CompanyScopeNote'
import type {
  CreateVMResponse,
  DeveloperVM,
  VMEnrollmentStatus,
} from '@/types/api'
import { extractApiError } from '@/lib/api-errors'

// --------------------------------------------------------------------------- #
// Design primitives — copied from ForgesSettingsPage to keep the              #
// "operator manifest" family visually consistent. Slight drift OK since the   #
// two pages are independently evolvable.                                      #
// --------------------------------------------------------------------------- #

function SectionIndex({ num, label }: { num: string; label: string }) {
  return (
    <div className="flex items-baseline gap-3">
      <span className="font-mono text-xs text-muted-foreground/60 tracking-[0.2em]">
        {num}
      </span>
      <h2 className="text-xl font-semibold tracking-tight">{label}</h2>
    </div>
  )
}

const STATUS_TONE: Record<VMEnrollmentStatus, string> = {
  pending: 'text-amber-500 dark:text-amber-400',
  online: 'text-emerald-500 dark:text-emerald-400',
  offline: 'text-muted-foreground',
  revoked: 'text-destructive',
}

// Per-row left accent rail — a colour-keyed "rack unit" marker that lets
// an operator read each VM's status down the left edge at a glance.
const STATUS_RAIL: Record<VMEnrollmentStatus, string> = {
  pending: 'border-amber-500/60',
  online: 'border-emerald-500/70',
  offline: 'border-border',
  revoked: 'border-destructive/55',
}

function StatusDot({
  status, className = '',
}: { status: VMEnrollmentStatus; className?: string }) {
  return (
    <span className={`${STATUS_TONE[status]} ${className}`} aria-hidden="true">
      ●
    </span>
  )
}

function formatEpochDate(seconds: number): string {
  if (!seconds) return '—'
  const d = new Date(seconds * 1000)
  return `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, '0')}-${String(d.getUTCDate()).padStart(2, '0')}`
}

function formatLastSeen(seconds: number): string {
  if (!seconds) return 'never'
  const now = Date.now() / 1000
  const delta = now - seconds
  if (delta < 60) return 'just now'
  if (delta < 3600) return `${Math.floor(delta / 60)}m ago`
  if (delta < 86400) return `${Math.floor(delta / 3600)}h ago`
  return `${Math.floor(delta / 86400)}d ago`
}

// --------------------------------------------------------------------------- #
// Add VM dialog — two phases: form → token display                            #
// --------------------------------------------------------------------------- #

const AVAILABLE_SCOPES = ['exec', 'dev_server', 'analysis'] as const
type ScopeKey = (typeof AVAILABLE_SCOPES)[number]
const DEFAULT_SCOPES: readonly ScopeKey[] = ['exec', 'dev_server']
const EXPIRY_CHOICES = [
  { days: 7, label: '7 days' },
  { days: 30, label: '30 days' },
  { days: 90, label: '90 days' },
  { days: 365, label: '365 days' },
] as const

interface AddVMDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
}

function AddVMDialog({ open, onOpenChange }: AddVMDialogProps) {
  const create = useCreateVM()
  const [name, setName] = useState('')
  const [scopes, setScopes] = useState<Set<ScopeKey>>(new Set(DEFAULT_SCOPES))
  const [expiresDays, setExpiresDays] = useState<number>(30)
  const [result, setResult] = useState<CreateVMResponse | null>(null)

  const handleClose = (next: boolean) => {
    if (!next) {
      // On close: reset local state so the next open starts fresh. The
      // minted token is intentionally discarded — it was one-shot by
      // design (knowledge entry T3.3.b).
      setName('')
      setScopes(new Set(DEFAULT_SCOPES))
      setExpiresDays(30)
      setResult(null)
    }
    onOpenChange(next)
  }

  const handleSubmit = async () => {
    if (!name.trim() || scopes.size === 0) return
    try {
      const resp = await create.mutateAsync({
        name: name.trim(),
        scopes: Array.from(scopes),
        expires_days: expiresDays,
      })
      setResult(resp)
    } catch (err) {
      const msg = extractApiError(err, 'Unknown error')
      toast.error(`Failed to enroll VM: ${msg}`)
    }
  }

  const toggleScope = (scope: ScopeKey) => {
    setScopes((prev) => {
      const next = new Set(prev)
      if (next.has(scope)) next.delete(scope)
      else next.add(scope)
      return next
    })
  }

  return (
    <Dialog open={open} onOpenChange={handleClose}>
      <DialogContent className="max-w-2xl">
        {result ? (
          <TokenDisplay result={result} onDone={() => handleClose(false)} />
        ) : (
          <>
            <DialogTitle className="font-semibold tracking-tight">
              Enrol developer VM
            </DialogTitle>
            <DialogDescription className="text-sm text-muted-foreground">
              AI Council mints a one-shot agent token. The VM installs it via the
              bootstrap snippet we&apos;ll show on the next step.
            </DialogDescription>

            <div className="mt-4 space-y-5">
              <div className="space-y-2">
                <Label htmlFor="vm-name" className="font-mono text-[11px] uppercase tracking-[0.18em]">
                  Name
                </Label>
                <Input
                  id="vm-name"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="e.g. laptop, office-desktop"
                  autoFocus
                />
              </div>

              <div className="space-y-2">
                <Label className="font-mono text-[11px] uppercase tracking-[0.18em]">
                  Scopes
                </Label>
                <div className="flex flex-wrap gap-2">
                  {AVAILABLE_SCOPES.map((scope) => {
                    const active = scopes.has(scope)
                    return (
                      <button
                        key={scope}
                        type="button"
                        onClick={() => toggleScope(scope)}
                        className={
                          'px-3 py-1.5 rounded-sm border text-xs font-mono transition-colors ' +
                          (active
                            ? 'border-foreground bg-foreground text-background'
                            : 'border-border/60 text-muted-foreground hover:text-foreground hover:border-border')
                        }
                      >
                        {active && <Check className="inline h-3 w-3 mr-1" />}
                        {scope}
                      </button>
                    )
                  })}
                </div>
              </div>

              <div className="space-y-2">
                <Label className="font-mono text-[11px] uppercase tracking-[0.18em]">
                  Expires in
                </Label>
                <div className="flex flex-wrap gap-2">
                  {EXPIRY_CHOICES.map(({ days, label }) => {
                    const active = expiresDays === days
                    return (
                      <button
                        key={days}
                        type="button"
                        onClick={() => setExpiresDays(days)}
                        className={
                          'px-3 py-1.5 rounded-sm border text-xs font-mono transition-colors ' +
                          (active
                            ? 'border-foreground bg-foreground text-background'
                            : 'border-border/60 text-muted-foreground hover:text-foreground hover:border-border')
                        }
                      >
                        {label}
                      </button>
                    )
                  })}
                </div>
              </div>
            </div>

            <div className="mt-6 flex items-center justify-end gap-2">
              <Button variant="ghost" onClick={() => handleClose(false)}>
                Cancel
              </Button>
              <Button
                onClick={handleSubmit}
                disabled={!name.trim() || scopes.size === 0 || create.isPending}
              >
                {create.isPending ? 'Enrolling…' : 'Enrol VM'}
              </Button>
            </div>
          </>
        )}
      </DialogContent>
    </Dialog>
  )
}

interface TokenDisplayProps {
  result: CreateVMResponse
  onDone: () => void
}

function TokenDisplay({ result, onDone }: TokenDisplayProps) {
  const [copiedField, setCopiedField] = useState<'token' | 'install' | null>(null)

  const copy = async (value: string, field: 'token' | 'install') => {
    try {
      await navigator.clipboard.writeText(value)
      setCopiedField(field)
      setTimeout(() => setCopiedField((prev) => (prev === field ? null : prev)), 2000)
    } catch {
      toast.error('Clipboard not available — copy manually.')
    }
  }

  return (
    <>
      <DialogTitle className="font-semibold tracking-tight flex items-center gap-2">
        <Check className="h-5 w-5 text-emerald-500" />
        VM enrolled — token issued once
      </DialogTitle>

      <div className="mt-3 rounded-sm border border-amber-500/40 bg-amber-500/5 p-3 flex gap-3">
        <AlertTriangle className="h-4 w-4 text-amber-500 shrink-0 mt-0.5" />
        <div className="text-xs text-foreground/90 leading-relaxed">
          This token is shown <strong>once</strong>. Copy it now — close this
          dialog and it&apos;s gone. A rotate flow lands later; for now, revoke
          and re-enrol if you lose it.
        </div>
      </div>

      <div className="mt-4 space-y-5 min-w-0">
        <div className="space-y-2 min-w-0">
          <div className="flex items-center justify-between">
            <span className="font-mono text-[11px] uppercase tracking-[0.18em] text-muted-foreground">
              Agent token
            </span>
            <Button
              variant="ghost"
              size="sm"
              className="font-mono text-[10px] uppercase tracking-[0.18em]"
              onClick={() => copy(result.token, 'token')}
              data-testid="copy-token-btn"
            >
              {copiedField === 'token' ? (
                <>
                  <Check className="h-3 w-3 mr-1" /> copied
                </>
              ) : (
                <>
                  <Copy className="h-3 w-3 mr-1" /> copy
                </>
              )}
            </Button>
          </div>
          <pre className="font-mono text-[11px] whitespace-pre-wrap break-all bg-muted/40 border border-border/60 rounded-sm p-3 max-h-32 overflow-auto">
            {result.token}
          </pre>
        </div>

        <div className="space-y-2 min-w-0">
          <div className="flex items-center justify-between">
            <span className="font-mono text-[11px] uppercase tracking-[0.18em] text-muted-foreground">
              Install command
            </span>
            <Button
              variant="ghost"
              size="sm"
              className="font-mono text-[10px] uppercase tracking-[0.18em]"
              onClick={() => copy(result.install_command, 'install')}
              data-testid="copy-install-btn"
            >
              {copiedField === 'install' ? (
                <>
                  <Check className="h-3 w-3 mr-1" /> copied
                </>
              ) : (
                <>
                  <Copy className="h-3 w-3 mr-1" /> copy
                </>
              )}
            </Button>
          </div>
          <pre className="font-mono text-[11px] whitespace-pre-wrap break-all bg-muted/40 border border-border/60 rounded-sm p-3 max-h-40 overflow-auto">
            {result.install_command}
          </pre>
          <p className="text-xs text-muted-foreground">
            Run this on your VM once.
          </p>
        </div>
      </div>

      <div className="mt-6 flex items-center justify-end gap-2">
        <Button onClick={onDone}>I&apos;ve saved the token</Button>
      </div>
    </>
  )
}

// --------------------------------------------------------------------------- #
// VM row (single manifest line)                                               #
// --------------------------------------------------------------------------- #

// --------------------------------------------------------------------------- #
// ToolkitCell — installed-vs-latest toolkit version + update affordance        #
// (T-VMU).  Mirrors the page vocabulary: mono micro-labels, amber for          #
// "needs attention", emerald for healthy, destructive for a failed update.     #
// --------------------------------------------------------------------------- #

function shortBundle(id: string): string {
  // Bundle ids are ``b`` + 12 hex; show a compact, still-recognisable form.
  return id.length > 9 ? `${id.slice(0, 9)}…` : id
}

interface ToolkitCellProps {
  vm: DeveloperVM
  isUpdating: boolean
  onUpdate: (vm: DeveloperVM) => void
}

function ToolkitCell({ vm, isUpdating, onUpdate }: ToolkitCellProps) {
  const installed = vm.installed_bundle_id
  const latest = vm.latest_bundle_id
  const updating = vm.update_status === TOOLKIT_UPDATING || isUpdating
  const failed = isToolkitFailure(vm.update_status)
  const upToDate = Boolean(installed) && Boolean(latest) && installed === latest
  // "available" deliberately includes the unknown-installed case so the
  // operator can still push the latest onto a never-reported VM.
  const updateAvailable = Boolean(latest) && installed !== latest
  const isTerminal = vm.enrollment_status === 'revoked'
  // The agent can only receive the dispatch when it's online — offline VMs
  // show the badge (informational) but not an Update button that would just
  // resolve to dispatch_failed. And only for a VM the caller manages (ADR-120).
  const canUpdate = vm.may_manage && updateAvailable && vm.enrollment_status === 'online'

  return (
    <div className="py-2 min-w-0">
      {/* Line 1: the installed bundle id, given its own line so it stays
          readable (no competing badge squeezing it to "b…"). */}
      <div
        className="font-mono text-xs text-foreground truncate"
        title={vm.agent_version || installed || 'unknown toolkit version'}
      >
        {installed
          ? shortBundle(installed)
          : <span className="text-muted-foreground/60">unknown</span>}
      </div>
      {/* Line 2: status badge + the inline Update affordance. */}
      {/* flex-wrap, not overflow: the badge and the UPDATE button are both
          shrink-0 and together exceed this column, so without wrapping they
          bled right into the neighbouring cell. Invisible until the cell
          beside them grew tall enough to collide. */}
      <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 min-w-0">
        {updating && (
          <span className="inline-flex shrink-0 items-center gap-1 font-mono text-[10px] uppercase tracking-[0.14em] text-amber-600 dark:text-amber-400">
            <Loader2 className="h-3 w-3 animate-spin" /> updating
          </span>
        )}
        {!updating && upToDate && (
          <span className="inline-flex shrink-0 items-center gap-1 font-mono text-[10px] uppercase tracking-[0.14em] text-emerald-600/80 dark:text-emerald-400/80">
            <Check className="h-3 w-3" /> up to date
          </span>
        )}
        {!updating && updateAvailable && (
          <span className="inline-flex shrink-0 items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.14em] text-amber-600 dark:text-amber-400">
            <span className="h-1.5 w-1.5 rounded-full bg-amber-500" aria-hidden="true" />
            available
          </span>
        )}
        {/* A terminal failure is only meaningful while the VM is NOT current —
            once it reports the latest bundle (e.g. a slow update that landed
            after the workflow gave up with ``timed_out``, or an out-of-band
            update) the stale failure is moot, so don't contradict "up to date". */}
        {!updating && failed && !upToDate && (
          <span
            className="shrink-0 font-mono text-[10px] uppercase tracking-[0.14em] text-destructive truncate"
            title={vm.update_error || vm.update_status}
          >
            {vm.update_status.replace(/_/g, ' ')}
          </span>
        )}
        {!isTerminal && canUpdate && (
          <button
            type="button"
            onClick={() => onUpdate(vm)}
            disabled={updating}
            data-testid={`vm-toolkit-update-${vm.id}`}
            aria-label={`Update toolkit on ${vm.name}`}
            className={
              'shrink-0 inline-flex items-center gap-1 rounded-sm border border-border/70 '
              + 'px-1.5 py-0.5 font-mono text-[10px] uppercase tracking-[0.16em] '
              + 'text-foreground/80 hover:text-foreground hover:border-foreground/40 '
              + 'transition-colors disabled:opacity-50 disabled:cursor-not-allowed'
            }
          >
            <Download className="h-3 w-3" /> update
          </button>
        )}
      </div>
    </div>
  )
}


/** The local agent on the Council server ships inside the server's own release, so the VM
 *  bundle it is compared with elsewhere says nothing about it — no badge, no Update. */
function CouncilHostToolkitCell({ vm }: { vm: DeveloperVM }) {
  return (
    <div className="py-2 min-w-0">
      <div
        className="font-mono text-xs text-foreground truncate"
        title={vm.agent_version || vm.installed_bundle_id || 'unknown toolkit version'}
      >
        {vm.agent_version || shortBundle(vm.installed_bundle_id) || (
          <span className="text-muted-foreground/60">unknown</span>
        )}
      </div>
      <div
        data-testid={`vm-toolkit-upgrade-note-${vm.id}`}
        className="mt-1 text-[11px] leading-snug text-muted-foreground"
        title="Comes with the AI Council installation: upgrading AI Council on its server updates it"
      >
        updated with AI Council
      </div>
    </div>
  )
}


/** Where the agent runs, when that is the Council server itself (RN-5.2). Framed rather than
 *  coloured: it is a fact about the machine, not a status like the word beside it. */
function CouncilServerMark({ vmId }: { vmId: string }) {
  return (
    <span
      data-testid={`vm-placement-${vmId}`}
      className={
        'inline-flex max-w-full min-w-0 items-center gap-1 rounded-sm border '
        + 'border-border/70 px-1 py-px font-mono text-[10px] uppercase '
        + 'tracking-[0.1em] leading-none text-foreground/70'
      }
      title="The local agent on the AI Council server itself, registered by its installation"
    >
      <Server className="h-3 w-3 shrink-0" aria-hidden="true" />
      <span className="truncate">AI Council server</span>
    </span>
  )
}


/** vm · id — status folded in (dot + name + word) so it no longer needs its own cramped
 *  column; the Council server's own agent says so beside its status (RN-5.2). */
function VmNameCell({ vm }: { vm: DeveloperVM }) {
  return (
    <div className="py-2 min-w-0">
      <div className="flex items-baseline gap-2 min-w-0 text-sm text-foreground">
        <StatusDot status={vm.enrollment_status} className="self-center" />
        <span className="font-medium truncate">{vm.name}</span>
        <span
          className={
            'shrink-0 font-mono text-[10px] uppercase tracking-[0.14em] '
            + 'leading-none ' + STATUS_TONE[vm.enrollment_status]
          }
        >
          {vm.enrollment_status}
        </span>
      </div>
      {/* The mark rides the id line: the name line is already full (dot, name, status) and a
          third fixed-width item there squeezed the name to nothing. */}
      <div className="mt-0.5 flex flex-wrap items-center gap-x-1.5 gap-y-0.5 min-w-0">
        {vm.placement === 'council_host' && <CouncilServerMark vmId={vm.id} />}
        <span className="font-mono text-[10px] text-muted-foreground truncate min-w-0" title={vm.id}>
          {vm.id}
        </span>
      </div>
    </div>
  )
}


/** The toolkit column: a developer machine's bundle and Update, or the Council server's note. */
function VmToolkitCell(props: ToolkitCellProps) {
  if (props.vm.placement === 'council_host') return <CouncilHostToolkitCell vm={props.vm} />
  return <ToolkitCell {...props} />
}


/** What a caller who does not manage a VM may still do with it: run tasks on it when it is open
 *  to their company (RN-D21), otherwise only look. */
function NotManagedMark({ vm }: { readonly vm: DeveloperVM }) {
  const runs = vm.may_run_tasks
  return (
    <span
      data-testid={`vm-${runs ? 'runs-tasks' : 'view-only'}-${vm.id}`}
      title={
        (runs ? 'Open to your company, so you can run tasks on it. ' : '')
        + 'Only its owner, a company manager, or someone given access to this VM can change it'
      }
      className="px-2 py-1 font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/60"
    >
      {runs ? 'runs tasks' : 'view only'}
    </span>
  )
}

interface VMRowProps {
  vm: DeveloperVM
  idx: number
  isRevoking: boolean
  isRemoving: boolean
  isUpdating: boolean
  onRevoke: (vm: DeveloperVM) => void
  onRemove: (vm: DeveloperVM) => void
  onEditHost: (vm: DeveloperVM) => void
  onUpdate: (vm: DeveloperVM) => void
  onAccess: (vm: DeveloperVM) => void
  canManageAccess: boolean
}

function VMRow({
  vm, idx, isRevoking, isRemoving, isUpdating, onRevoke, onRemove, onEditHost,
  onUpdate, onAccess, canManageAccess,
}: VMRowProps) {
  const isTerminal = vm.enrollment_status === 'revoked'
  const hasHost = Boolean(vm.vm_host)
  // A VM `Developer VMs · View` lets the caller see but not act on (ADR-120).
  const manages = vm.may_manage
  return (
    <div className="contents group">
      {/* # + a status-coloured accent rail; self-stretch makes the rail
          span the full (multi-line) row height. */}
      <div
        className={
          'self-stretch border-l-2 pl-3 font-mono text-xs text-muted-foreground '
          + `tabular-nums py-2 ${STATUS_RAIL[vm.enrollment_status]}`
        }
      >
        {String(idx + 1).padStart(2, '0')}
      </div>
      <VmNameCell vm={vm} />
      {/* host — value + edit pencil on ONE line (pencil is shrink-0 so it
          never wraps below); the full address shows on hover. */}
      <div
        data-testid={`vm-host-cell-${vm.id}`}
        className="py-2 min-w-0 flex items-center gap-1.5"
      >
        {hasHost ? (
          <span
            data-testid={`vm-host-value-${vm.id}`}
            className="font-mono text-xs text-foreground truncate min-w-0"
            title={vm.vm_host}
          >
            {vm.vm_host}
          </span>
        ) : (
          <span
            data-testid={`vm-host-unset-${vm.id}`}
            className={
              'shrink-0 font-mono text-[10px] uppercase tracking-[0.14em] '
              + 'text-amber-600 dark:text-amber-400'
            }
            title="vm_host required for dev-server preview proxying"
          >
            unset
          </span>
        )}
        {manages && !isTerminal && (
          <button
            type="button"
            onClick={() => onEditHost(vm)}
            data-testid={`vm-host-edit-${vm.id}`}
            aria-label={`Edit network address for ${vm.name}`}
            className="shrink-0 inline-flex items-center text-muted-foreground/50 hover:text-foreground transition-colors"
          >
            <Pencil className="h-3 w-3" />
          </button>
        )}
      </div>
      <VmToolkitCell vm={vm} isUpdating={isUpdating} onUpdate={onUpdate} />
      <VmResourcesCell vm={vm} />
      <div className="font-mono text-xs text-muted-foreground tabular-nums py-2 whitespace-nowrap">
        {formatLastSeen(vm.last_seen_at)}
      </div>
      <div className="font-mono text-xs text-muted-foreground tabular-nums py-2 whitespace-nowrap">
        {formatEpochDate(vm.created_at)}
      </div>
      <div className="flex items-start justify-end gap-1 py-1.5">
        {(canManageAccess || manages) && !isTerminal && (
          <Button
            variant="ghost"
            size="sm"
            onClick={() => onAccess(vm)}
            data-testid={`vm-access-${vm.id}`}
            className="h-6 px-2 font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70 hover:text-foreground"
          >
            access
          </Button>
        )}
        {!manages && <NotManagedMark vm={vm} />}
        {manages && !isTerminal && (
          <Button
            variant="ghost"
            size="sm"
            onClick={() => onRevoke(vm)}
            disabled={isRevoking}
            className="h-6 px-2 font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70 hover:text-destructive"
          >
            revoke
          </Button>
        )}
        {manages && isTerminal && (
          // Already revoked — the operator can now permanently purge the
          // dead record so it stops cluttering the list (T-VM-purge).
          <Button
            variant="ghost"
            size="sm"
            onClick={() => onRemove(vm)}
            disabled={isRemoving}
            data-testid={`vm-remove-${vm.id}`}
            className="h-6 px-2 font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70 hover:text-destructive"
          >
            remove
          </Button>
        )}
      </div>
    </div>
  )
}


// --------------------------------------------------------------------------- #
// EditHostDialog — small modal for setting/clearing vm.vm_host                #
// (T10.4.followup-b.1).  Defence-in-depth client-side validation matches      #
// the state-service servicer's rules: empty clears, ≤255 chars, no scheme    #
// prefix.  Server-side validation is still the source of truth; this just    #
// gives the operator an inline error before the round-trip.                  #
// --------------------------------------------------------------------------- #


// Inside a character class `-` only needs escaping when not at the
// end/start; placing it last lets us drop the backslash.
const SCHEME_PREFIX_RE = /^[a-z][a-z0-9+.-]*:\/\//i


function validateVMHostInput(value: string): string | null {
  const trimmed = value.trim()
  if (!trimmed) return null  // empty is valid — clears the column
  if (trimmed.length > 255) return 'Max 255 characters'
  if (SCHEME_PREFIX_RE.test(trimmed)) {
    return 'Drop the scheme prefix — this is a network address, not a URL'
  }
  // Reject port suffix: any `:` outside brackets means the operator
  // typed ``host:port``, which Caddy would compose as ``host:port:port``
  // and fail to dial.  Matches state-service ``_is_bracketed_ipv6_only``
  // from T10.4.c.0 — bracketed IPv6 (``[2001:db8::1]``) is fine because
  // the colons live inside the brackets; bare ``192.168.1.50:3000`` is
  // the trap we're guarding against.
  if (trimmed.startsWith('[') && trimmed.includes(']')) {
    const afterBracket = trimmed.split(']').pop() ?? ''
    if (afterBracket.includes(':')) {
      return 'Drop the port suffix — AI Council allocates dev-server ports'
    }
  } else if (trimmed.includes(':')) {
    return 'Drop the port suffix — AI Council allocates dev-server ports'
  }
  return null
}


interface EditHostDialogProps {
  vm: DeveloperVM | null
  onClose: () => void
}


function EditHostDialog({ vm, onClose }: EditHostDialogProps) {
  const setHost = useSetVMHost()
  const [value, setValue] = useState('')
  const [validationError, setValidationError] = useState<string | null>(null)
  const open = vm !== null

  // Sync the input to the current vm.vm_host every time the dialog
  // opens for a fresh row — without this, switching from one VM to
  // another while the dialog was open would reuse the prior value.
  // Using a ref-style reset on `vm.id` change rather than useEffect
  // keeps the state machine simple.
  const [lastVmId, setLastVmId] = useState<string | null>(null)
  if (vm && lastVmId !== vm.id) {
    setValue(vm.vm_host ?? '')
    setValidationError(null)
    setLastVmId(vm.id)
  }
  if (!vm && lastVmId !== null) setLastVmId(null)

  const handleSubmit = async () => {
    if (!vm) return
    const err = validateVMHostInput(value)
    if (err) {
      setValidationError(err)
      return
    }
    try {
      await setHost.mutateAsync({ vm_id: vm.id, vm_host: value.trim() })
      toast.success(
        value.trim() ? `Updated network address for ${vm.name}` : `Cleared network address for ${vm.name}`,
      )
      onClose()
    } catch (e) {
      // Server-side validation that the client missed (or just an
      // upstream blip).  Toast + leave the dialog open so the
      // operator can correct without losing what they typed.
      const msg = extractAxiosDetail(e) ?? 'Unknown error'
      toast.error(`Failed to update network address: ${msg}`)
    }
  }

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-w-lg" data-testid="vm-host-edit-dialog">
        <DialogTitle className="font-semibold tracking-tight">
          {vm ? `Network address — ${vm.name}` : 'Network address'}
        </DialogTitle>
        <DialogDescription className="text-sm text-muted-foreground">
          AI Council&apos;s dev-server preview proxy reaches this VM at
          the address below. Use a bare hostname (e.g. <code>vm-laptop.lan</code>),
          IPv4 (e.g. <code>192.168.1.50</code>), or bracketed IPv6
          (e.g. <code>[fe80::1]</code>). No scheme prefix. Leave empty to
          clear the column (the dev-server feature will fail with a clear
          error until set again).
        </DialogDescription>
        <div className="mt-4 space-y-2">
          <Label
            htmlFor="vm-host-input"
            className="font-mono text-[11px] uppercase tracking-[0.18em]"
          >
            vm_host
          </Label>
          <Input
            id="vm-host-input"
            data-testid="vm-host-input"
            value={value}
            onChange={(e) => {
              setValue(e.target.value)
              setValidationError(null)
            }}
            placeholder="192.168.1.50"
            autoFocus
            className="font-mono"
          />
          {validationError && (
            <p
              data-testid="vm-host-validation-error"
              className="text-destructive text-xs"
            >
              {validationError}
            </p>
          )}
        </div>
        <div className="mt-6 flex items-center justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button
            onClick={handleSubmit}
            disabled={setHost.isPending}
            data-testid="vm-host-save-btn"
          >
            {setHost.isPending ? 'Saving…' : 'Save'}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  )
}


function extractAxiosDetail(err: unknown): string | null {
  if (err && typeof err === 'object') {
    const maybe = err as {
      response?: { data?: { detail?: string } | string }
      message?: string
    }
    const data = maybe.response?.data
    if (typeof data === 'object' && data && typeof data.detail === 'string') {
      return data.detail
    }
    if (typeof data === 'string' && data) return data
    if (maybe.message) return maybe.message
  }
  return null
}

// --------------------------------------------------------------------------- #
// Page                                                                        #
// --------------------------------------------------------------------------- #

export default function VMsSettingsPage() {
  const { data, isLoading, isError, refetch } = useVMs()
  const revoke = useRevokeVM()
  const del = useDeleteVM()
  const updateToolkit = useUpdateToolkit()
  const [addOpen, setAddOpen] = useState(false)
  const [confirmRevoke, setConfirmRevoke] = useState<DeveloperVM | null>(null)
  const [confirmRemove, setConfirmRemove] = useState<DeveloperVM | null>(null)
  const [editHost, setEditHost] = useState<DeveloperVM | null>(null)
  // ADR-041 phase 8.1.b.ii: per-VM access grants — only managers/admins manage them.
  const [accessVm, setAccessVm] = useState<DeveloperVM | null>(null)
  const { isPlatformAdmin, isCompanyManager, can } = usePermissions()
  const canManageAccess = isPlatformAdmin || isCompanyManager
  // Enrolling a NEW VM is the one area action (`settings:vms:edit`, ADR-041 phase 8.1).
  const canEnrol = can('settings', 'vms', 'edit')
  // Revoked VMs are terminal dead records — kept for audit but hidden from
  // the working list by default so it can't grow unbounded. The operator
  // reveals them on demand (and can then permanently purge each one).
  const [showRevoked, setShowRevoked] = useState(false)

  const vms = data?.vms ?? []
  const activeCompany = useActiveCompany()
  const activeVMs = vms.filter((v) => v.enrollment_status !== 'revoked')
  const revokedVMs = vms.filter((v) => v.enrollment_status === 'revoked')
  const onlineCount = vms.filter((v) => v.enrollment_status === 'online').length
  const revokedCount = revokedVMs.length
  const activeCount = activeVMs.length
  // Active rows always show; revoked ones append below only when revealed.
  const visibleVMs = showRevoked ? [...activeVMs, ...revokedVMs] : activeVMs

  const handleRevoke = (vm: DeveloperVM) => {
    revoke.mutate(
      { vm_id: vm.id },
      {
        onSuccess: () => toast.success(`Revoked ${vm.name}`),
        onError: () => toast.error(`Failed to revoke ${vm.name}`),
      },
    )
  }

  const handleRemove = (vm: DeveloperVM) => {
    del.mutate(
      { vm_id: vm.id },
      {
        onSuccess: () => toast.success(`Removed ${vm.name}`),
        onError: () => toast.error(`Failed to remove ${vm.name}`),
      },
    )
  }

  const handleUpdateToolkit = (vm: DeveloperVM) => {
    updateToolkit.mutate(
      { vm_id: vm.id },
      {
        onSuccess: () => toast.success(`Updating ${vm.name} to the latest toolkit…`),
        onError: (err) => {
          // 409 = an update is already in flight; surface it distinctly.
          const status = (err as { response?: { status?: number } })?.response?.status
          toast.error(
            status === 409
              ? `An update is already in progress for ${vm.name}`
              : `Failed to start update for ${vm.name}`,
          )
        },
      },
    )
  }

  if (isLoading) {
    return (
      <div className="flex items-center justify-center h-64">
        <LoadingSpinner />
      </div>
    )
  }

  return (
    <div className="mx-auto max-w-6xl p-8 md:p-12">
      <header className="mb-10">
        <div className="flex items-baseline gap-4 mb-3">
          <span className="font-mono text-xs text-muted-foreground/60 tracking-[0.2em]">
            settings
          </span>
          <span className="text-muted-foreground/30">/</span>
          <span className="font-mono text-xs text-muted-foreground/60 tracking-[0.2em]">
            developer-vms
          </span>
        </div>
        <h1 className="text-4xl font-semibold tracking-tight leading-[1.05]">
          Developer VMs
        </h1>
        <p className="mt-4 max-w-2xl text-sm text-muted-foreground leading-relaxed">
          VMs that run your council-agent daemon. Each carries a scoped,
          expiring token. Revoking cascades onto the token ledger — the agent
          loses access on the next RPC.
        </p>

        <div className="mt-6 flex items-center gap-x-6 gap-y-2 text-xs font-mono uppercase tracking-[0.18em] flex-wrap border-t border-b border-border/60 py-3">
          <span className="flex items-center gap-2">
            <span className="text-muted-foreground/60">total</span>
            <span className="tabular-nums text-foreground">
              {String(vms.length).padStart(2, '0')}
            </span>
          </span>
          <span className="text-muted-foreground/30">·</span>
          <span className="flex items-center gap-2">
            <StatusDot status="online" />
            <span className="text-muted-foreground">
              online · {onlineCount}
            </span>
          </span>
          <span className="flex items-center gap-2">
            <span className="text-muted-foreground/60">active</span>
            <span className="tabular-nums text-foreground">
              {activeCount}
            </span>
          </span>
          <span className="flex items-center gap-2">
            <StatusDot status="revoked" />
            <span className="text-muted-foreground">
              revoked · {revokedCount}
            </span>
          </span>
        </div>
      </header>

      {isError && (
        <div className="mb-8 border border-destructive/40 bg-destructive/5 p-4 rounded-sm">
          <p className="text-sm">Could not load VM registry.</p>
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

      <section className="border-t border-border/60 pt-6">
        <div className="flex items-start justify-between gap-6 flex-wrap mb-5">
          <SectionIndex num="01" label="Registry" />
          {canEnrol && (
            <Button
              size="sm"
              onClick={() => setAddOpen(true)}
              className="font-mono text-[11px] uppercase tracking-[0.18em]"
            >
              <Plus className="h-3 w-3 mr-1" />
              enrol vm
            </Button>
          )}
        </div>
        {!canEnrol && (
          <PermissionNote className="mb-5">
            Enrolling a VM needs{' '}
            <GrantName>{grantLabel('settings', 'vms', 'edit')}</GrantName>.
          </PermissionNote>
        )}

        {revokedCount > 0 && (
          <div className="mb-4 flex justify-end">
            <button
              type="button"
              onClick={() => setShowRevoked((s) => !s)}
              aria-pressed={showRevoked}
              data-testid="toggle-show-revoked"
              className="inline-flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70 hover:text-foreground transition-colors"
            >
              {showRevoked ? (
                <EyeOff className="h-3 w-3" />
              ) : (
                <Eye className="h-3 w-3" />
              )}
              {showRevoked ? 'hide revoked' : `show revoked · ${revokedCount}`}
            </button>
          </div>
        )}

        {vms.length === 0 ? (
          <div className="border border-dashed border-border/60 rounded-sm p-10 text-center">
            <p className="text-sm text-muted-foreground">
              {/* Name the scope when there is more than one, so an empty list
                  cannot be mistaken for "no VMs anywhere". */}
              {activeCompany.canSwitch
                ? `No VMs in ${activeCompany.name}.`
                : 'No VMs enrolled yet.'}
            </p>
            {canEnrol && (
              <Button
                size="sm"
                variant="outline"
                onClick={() => setAddOpen(true)}
                className="mt-4 font-mono text-[11px] uppercase tracking-[0.18em]"
              >
                <Plus className="h-3 w-3 mr-1" />
                enrol your first vm
              </Button>
            )}
            <CompanyScopeNote what="VMs" />
          </div>
        ) : visibleVMs.length === 0 ? (
          // All VMs are revoked and currently hidden — keep the list clean
          // but tell the operator where they went (the toggle above reveals
          // them).
          <div
            data-testid="all-revoked-hint"
            className="border border-dashed border-border/60 rounded-sm p-10 text-center"
          >
            <p className="text-sm text-muted-foreground">
              No active VMs. {revokedCount} revoked{' '}
              {revokedCount === 1 ? 'VM is' : 'VMs are'} hidden — use{' '}
              <span className="font-mono text-xs">show revoked</span> above to
              review or remove them.
            </p>
          </div>
        ) : (
          // The vm · id column holds the status dot, the name and the status word; with a floor
          // of 0 the fixed columns beside it squeezed it to ~50px inside max-w-5xl, so every
          // name truncated to nothing and the status word ran into the host column. It keeps a
          // floor now, and a registry too wide for a small window scrolls inside itself.
          <div className="relative overflow-x-auto border-l border-border/50 pl-3 sm:ml-10 sm:pl-5">
            <div className="grid grid-cols-[auto_minmax(7rem,1.5fr)_minmax(7rem,1fr)_minmax(8rem,1.1fr)_minmax(8.5rem,0.9fr)_auto_auto_auto] gap-x-4 gap-y-2 items-start text-sm">
              <div className="pl-3 font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70 py-2">
                #
              </div>
              <div className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70 py-2">
                vm · id
              </div>
              <div className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70 py-2">
                host
              </div>
              <div className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70 py-2">
                toolkit
              </div>
              <div className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70 py-2 whitespace-nowrap">
                resources
              </div>
              <div className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70 py-2 whitespace-nowrap">
                last seen
              </div>
              <div className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70 py-2 whitespace-nowrap">
                enrolled
              </div>
              <div className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70 text-right py-2">
                action
              </div>

              {visibleVMs.map((vm, idx) => (
                <VMRow
                  key={vm.id}
                  vm={vm}
                  idx={idx}
                  isRevoking={
                    revoke.isPending && revoke.variables?.vm_id === vm.id
                  }
                  isRemoving={
                    del.isPending && del.variables?.vm_id === vm.id
                  }
                  isUpdating={
                    updateToolkit.isPending
                    && updateToolkit.variables?.vm_id === vm.id
                  }
                  onRevoke={setConfirmRevoke}
                  onRemove={setConfirmRemove}
                  onEditHost={setEditHost}
                  onUpdate={handleUpdateToolkit}
                  onAccess={setAccessVm}
                  canManageAccess={canManageAccess}
                />
              ))}
            </div>
          </div>
        )}
      </section>

      <AddVMDialog open={addOpen} onOpenChange={setAddOpen} />

      <EditHostDialog vm={editHost} onClose={() => setEditHost(null)} />

      {accessVm && (
        <VmAccessDialog
          vm={accessVm}
          canManageRoles={canManageAccess}
          open={accessVm !== null}
          onOpenChange={(o) => !o && setAccessVm(null)}
        />
      )}

      <ConfirmDialog
        open={confirmRevoke !== null}
        onOpenChange={(open) => {
          if (!open) setConfirmRevoke(null)
        }}
        tone="destructive"
        title="Revoke this VM?"
        description="The agent daemon loses access on its next RPC. All issued tokens for this VM are invalidated. You can always enrol the VM again with a fresh token."
        itemHint="VM"
        itemName={confirmRevoke?.name}
        confirmLabel="Revoke"
        isPending={revoke.isPending}
        onConfirm={() => {
          if (confirmRevoke) {
            handleRevoke(confirmRevoke)
            setConfirmRevoke(null)
          }
        }}
      />

      <ConfirmDialog
        open={confirmRemove !== null}
        onOpenChange={(open) => {
          if (!open) setConfirmRemove(null)
        }}
        tone="destructive"
        title="Remove this VM permanently?"
        description="This erases the revoked VM from the registry for good — it can't be undone (the audit log keeps a record of the removal). The VM was already revoked, so no access changes; this only clears the dead entry from the list."
        itemHint="VM"
        itemName={confirmRemove?.name}
        confirmLabel="Remove"
        isPending={del.isPending}
        onConfirm={() => {
          if (confirmRemove) {
            handleRemove(confirmRemove)
            setConfirmRemove(null)
          }
        }}
      />

      <footer className="mt-16 border-t border-border/40 pt-4 flex items-center justify-between">
        <span className="font-mono text-[10px] uppercase tracking-[0.22em] text-muted-foreground/50">
          ai council · developer · vms
        </span>
        <span className="font-mono text-[10px] uppercase tracking-[0.22em] text-muted-foreground/50">
          one-shot · scope-gated · revocation-ledgered
        </span>
      </footer>
    </div>
  )
}
