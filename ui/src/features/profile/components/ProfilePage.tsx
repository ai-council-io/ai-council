import { useState } from 'react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import { Separator } from '@/components/ui/separator'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import {
  useProfile,
  useChangePassword,
  useApiKeys,
  useCreateApiKey,
  useRevokeApiKey,
  useRegenerateApiKey,
  useToggleDraftMode,
} from '../api/use-profile'
import { toast } from 'sonner'
import {
  User,
  KeyRound,
  Lock,
  Plus,
  RefreshCw,
  Trash2,
  Copy,
  Check,
  ShieldCheck,
  Eye,
  EyeOff,
  FileEdit,
  Terminal,
} from 'lucide-react'
import { Switch } from '@/components/ui/switch'
import { useAuth } from '@/features/auth/hooks/use-auth'
import { usePermissions } from '@/features/auth/hooks/use-permissions'
import { GrantName, PermissionNote } from '@/components/common/PermissionNote'
import { grantLabel } from '@/features/admin/roles/catalog'
import type { ApiKeyInfo, ApiKeyListResponse } from '@/types/api'
import type { ApiKeyCreatedResponse } from '../api/types'
import { ApiKeyTable, RevokedApiKeys } from './ApiKeyTable'
import { ContextDeliverySection } from './ContextDeliverySection'
import { MyComputersSection } from './MyComputersSection'

function DraftModeSection({ canChange }: Readonly<{ canChange: boolean }>) {
  const { user, setToken, token } = useAuth()
  const toggleDraft = useToggleDraftMode()
  const currentlyEnabled = user?.draft_mode ?? false

  const handleToggle = (checked: boolean) => {
    toggleDraft.mutate(checked, {
      onSuccess: async (data) => {
        // Force token refresh to get a new JWT with updated draft_mode.
        // Uses the shared single-flight refresher so this rotation reuses
        // any in-flight refresh from another tab (ADR-028).
        const { refreshAccessToken } = await import('@/lib/auth-refresh')
        const result = await refreshAccessToken()
        if (result) {
          setToken(result.access_token, {
            ...result.user,
            draft_mode: data.draft_mode,
          })
        } else if (user && token) {
          // Refresh failed (network blip / refresh chain dead) — keep the
          // existing JWT but reflect the toggle locally; the next API call
          // will pick up the new draft_mode after a real refresh.
          setToken(token, { ...user, draft_mode: data.draft_mode })
        }
        toast.success(
          data.draft_mode
            ? 'Draft mode enabled — new knowledge and conventions will be created as drafts'
            : 'Draft mode disabled — new entries will be created normally',
        )
      },
      onError: () => {
        toast.error('Failed to toggle draft mode')
      },
    })
  }

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center gap-2">
          <FileEdit className="h-5 w-5 text-muted-foreground" />
          <div>
            <CardTitle className="text-lg">Draft Mode</CardTitle>
            <CardDescription>
              Control how new knowledge entries and conventions are created
            </CardDescription>
          </div>
        </div>
      </CardHeader>
      <CardContent>
        <div className="flex items-start gap-4 max-w-lg">
          <Switch
            checked={currentlyEnabled}
            onCheckedChange={handleToggle}
            disabled={!canChange || toggleDraft.isPending}
            aria-label="Toggle draft mode"
          />
          <div className="space-y-1.5">
            <p className="text-sm font-medium">
              {currentlyEnabled ? 'Draft mode is active' : 'Draft mode is off'}
            </p>
            <p className="text-sm text-muted-foreground">
              While draft mode is on, the knowledge entries and conventions you create yourself
              are saved as drafts — here in the UI, and through MCP or the API with your own API
              key. Only you can see a draft until you approve it.
            </p>
            {/* ADR-167: the task agent's token carries no draft mode — pinned by
                tests/unit/api_gateway/test_a_task_agent_writes_no_drafts.py. */}
            <p className="text-sm text-muted-foreground">
              Task agents running on a VM do not write drafts. What they record shows on the
              task&apos;s branch, and reaches the default branch when that branch is merged.
            </p>
            <p className="text-sm text-muted-foreground">
              Find your drafts under Knowledge → Show my drafts, which lists them from every
              branch, and under Conventions → the drafts chip.
            </p>
            {currentlyEnabled && (
              <p className="text-xs text-amber-600 dark:text-amber-400 mt-2">
                You are currently in draft mode. New entries will not be visible to others
                until approved.
              </p>
            )}
            {!canChange && (
              <p className="text-xs text-muted-foreground">
                Switching it needs <GrantName>{grantLabel('settings', 'profile', 'edit')}</GrantName>.
              </p>
            )}
          </div>
        </div>
      </CardContent>
    </Card>
  )
}

function PasswordSection() {
  const changePassword = useChangePassword()
  const [oldPassword, setOldPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [showOld, setShowOld] = useState(false)
  const [showNew, setShowNew] = useState(false)

  const mismatch = confirmPassword.length > 0 && newPassword !== confirmPassword
  const tooShort = newPassword.length > 0 && newPassword.length < 8
  const canSubmit = oldPassword && newPassword.length >= 8 && newPassword === confirmPassword && !changePassword.isPending

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault()
    changePassword.mutate(
      { old_password: oldPassword, new_password: newPassword },
      {
        onSuccess: () => {
          toast.success('Password changed successfully')
          setOldPassword('')
          setNewPassword('')
          setConfirmPassword('')
        },
        onError: (err) => {
          const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail
          toast.error(detail ?? 'Failed to change password')
        },
      },
    )
  }

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center gap-2">
          <Lock className="h-5 w-5 text-muted-foreground" />
          <CardTitle className="text-lg">Change Password</CardTitle>
        </div>
        <CardDescription>Update your account password</CardDescription>
      </CardHeader>
      <CardContent>
        <form onSubmit={handleSubmit} className="space-y-4 max-w-md">
          <div className="space-y-2">
            <Label htmlFor="old-pw">Current Password</Label>
            <div className="relative">
              <Input
                id="old-pw"
                type={showOld ? 'text' : 'password'}
                value={oldPassword}
                onChange={(e) => setOldPassword(e.target.value)}
                autoComplete="current-password"
              />
              <button
                type="button"
                className="absolute right-2 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
                onClick={() => setShowOld(!showOld)}
                tabIndex={-1}
              >
                {showOld ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
              </button>
            </div>
          </div>
          <div className="space-y-2">
            <Label htmlFor="new-pw">New Password</Label>
            <div className="relative">
              <Input
                id="new-pw"
                type={showNew ? 'text' : 'password'}
                value={newPassword}
                onChange={(e) => setNewPassword(e.target.value)}
                autoComplete="new-password"
              />
              <button
                type="button"
                className="absolute right-2 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
                onClick={() => setShowNew(!showNew)}
                tabIndex={-1}
              >
                {showNew ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
              </button>
            </div>
            {tooShort && (
              <p className="text-xs text-destructive">Must be at least 8 characters</p>
            )}
          </div>
          <div className="space-y-2">
            <Label htmlFor="confirm-pw">Confirm New Password</Label>
            <Input
              id="confirm-pw"
              type="password"
              value={confirmPassword}
              onChange={(e) => setConfirmPassword(e.target.value)}
              autoComplete="new-password"
            />
            {mismatch && (
              <p className="text-xs text-destructive">Passwords do not match</p>
            )}
          </div>
          <Button type="submit" disabled={!canSubmit} size="sm">
            {changePassword.isPending ? 'Changing...' : 'Update Password'}
          </Button>
        </form>
      </CardContent>
    </Card>
  )
}

function NewKeyBanner({
  keyData,
  onDismiss,
}: Readonly<{ keyData: ApiKeyCreatedResponse; onDismiss: () => void }>) {
  const [copied, setCopied] = useState(false)

  const handleCopy = async () => {
    await navigator.clipboard.writeText(keyData.raw_key)
    setCopied(true)
    toast.success('API key copied to clipboard')
    setTimeout(() => setCopied(false), 2000)
  }

  return (
    <div className="rounded-lg border border-primary/30 bg-primary/5 p-4 space-y-3">
      <div className="flex items-start justify-between">
        <div className="flex items-center gap-2">
          <ShieldCheck className="h-5 w-5 text-primary" />
          <p className="text-sm font-semibold">New API Key Created</p>
        </div>
        <Button variant="ghost" size="sm" onClick={onDismiss} className="text-xs">
          Dismiss
        </Button>
      </div>
      <p className="text-xs text-muted-foreground">
        Copy this key now. It will not be shown again.
      </p>
      <div className="flex items-center gap-2">
        <code className="flex-1 rounded-md bg-muted px-3 py-2 text-sm font-mono break-all select-all">
          {keyData.raw_key}
        </code>
        <Button variant="outline" size="icon" onClick={handleCopy} className="shrink-0">
          {copied ? <Check className="h-4 w-4 text-primary" /> : <Copy className="h-4 w-4" />}
        </Button>
      </div>

      {keyData.install_command && (
        <div className="space-y-3 border-t border-primary/20 pt-3">
          <div className="space-y-1">
            <div className="flex items-center gap-2">
              <Terminal className="h-4 w-4 text-muted-foreground" />
              <p className="text-sm font-medium">Install AI Council on your machine</p>
            </div>
            <p className="text-xs text-muted-foreground">
              Run the command for your system on your work machine. It installs AI Council into the coding agents it finds there and connects them to this AI Council under this key.
            </p>
          </div>
          <InstallCommand label="Linux and macOS (Terminal)" command={keyData.install_command} />
          {keyData.install_command_windows && (
            <InstallCommand label="Windows (PowerShell)" command={keyData.install_command_windows} />
          )}
        </div>
      )}
    </div>
  )
}

function InstallCommand({ label, command }: Readonly<{ label: string; command: string }>) {
  const [copied, setCopied] = useState(false)

  const handleCopy = async () => {
    await navigator.clipboard.writeText(command)
    setCopied(true)
    toast.success(`${label} command copied to clipboard`)
    setTimeout(() => setCopied(false), 2000)
  }

  return (
    <div className="space-y-1">
      <p className="text-xs font-medium text-muted-foreground">{label}</p>
      <div className="flex items-center gap-2">
        <code className="min-w-0 flex-1 rounded-md bg-muted px-3 py-2 text-xs font-mono break-all select-all">
          {command}
        </code>
        <Button
          variant="outline"
          size="icon"
          onClick={handleCopy}
          className="shrink-0"
          aria-label={`Copy the ${label} command`}
        >
          {copied ? <Check className="h-4 w-4 text-primary" /> : <Copy className="h-4 w-4" />}
        </Button>
      </div>
    </div>
  )
}

function ApiKeysList({
  keys,
  isLoading,
  canManage,
  revoking,
  onRevoke,
}: Readonly<{
  keys: ApiKeyListResponse['keys']
  isLoading: boolean
  canManage: boolean
  revoking: boolean
  onRevoke: (keyId: string) => void
}>) {
  if (isLoading) {
    return (
      <div className="flex justify-center py-8">
        <LoadingSpinner />
      </div>
    )
  }
  const active = keys.filter((k) => k.is_active)
  const revoked = keys.filter((k) => !k.is_active)
  const revokeButton = (key: ApiKeyInfo) => canManage && (
    <Button
      variant="ghost" size="icon" className="h-7 w-7 text-destructive hover:text-destructive"
      onClick={() => onRevoke(key.id)} disabled={revoking} title={`Revoke ${key.name}`}
    >
      <Trash2 className="h-3.5 w-3.5" />
    </Button>
  )
  return (
    <div className="space-y-4">
      {active.length > 0 ? <ApiKeyTable keys={active} actionFor={revokeButton} /> : (
        <p className="text-sm text-muted-foreground text-center py-6">
          {revoked.length > 0 ? 'No active API keys.' : 'No API keys yet.'} Create one to authenticate MCP server and hooks.
        </p>
      )}
      <RevokedApiKeys keys={revoked} canManage={canManage} />
    </div>
  )
}

/**
 * One's own API keys (ADR-120): `Profile · View` lists them, `Profile · Edit`
 * creates, regenerates and revokes them — the gateway's split, drawn here so a
 * member sees why a control is absent rather than a button that answers 403.
 */
function ApiKeysSection({ canSee, canManage }: Readonly<{ canSee: boolean; canManage: boolean }>) {
  const { data: keysData, isLoading } = useApiKeys(canSee)
  const createKey = useCreateApiKey()
  const revokeKey = useRevokeApiKey()
  const regenerateKey = useRegenerateApiKey()
  const [newKey, setNewKey] = useState<ApiKeyCreatedResponse | null>(null)
  const [createOpen, setCreateOpen] = useState(false)
  const [keyName, setKeyName] = useState('default')

  const keys = keysData?.keys ?? []
  const activeKeys = keys.filter((k) => k.is_active)

  const handleCreate = () => {
    createKey.mutate(keyName || 'default', {
      onSuccess: (data) => {
        setNewKey(data)
        setCreateOpen(false)
        setKeyName('default')
        toast.success('API key created')
      },
      onError: () => toast.error('Failed to create API key'),
    })
  }

  const handleRegenerate = () => {
    regenerateKey.mutate('default', {
      onSuccess: (data) => {
        setNewKey(data)
        toast.success('API key regenerated — all previous keys revoked')
      },
      onError: () => toast.error('Failed to regenerate'),
    })
  }

  const handleRevoke = (keyId: string) => {
    revokeKey.mutate(keyId, {
      onSuccess: (r) => toast.success(r.already_revoked ? 'API key was already revoked' : 'API key revoked'),
      onError: () => toast.error('Failed to revoke'),
    })
  }

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <KeyRound className="h-5 w-5 text-muted-foreground" />
            <div>
              <CardTitle className="text-lg">API Keys</CardTitle>
              <CardDescription>
                Tokens for MCP server and hooks access
              </CardDescription>
            </div>
          </div>
          {canManage && (
          <div className="flex gap-2">
            <Button
              variant="outline"
              size="sm"
              onClick={handleRegenerate}
              disabled={regenerateKey.isPending}
            >
              <RefreshCw className="h-3.5 w-3.5 mr-1" />
              Regenerate
            </Button>
            <Dialog open={createOpen} onOpenChange={setCreateOpen}>
              <DialogTrigger asChild>
                <Button size="sm">
                  <Plus className="h-3.5 w-3.5 mr-1" />
                  Create Key
                </Button>
              </DialogTrigger>
              <DialogContent>
                <DialogHeader>
                  <DialogTitle>Create API Key</DialogTitle>
                  <DialogDescription>
                    Give the key a descriptive name (e.g. "laptop-hooks", "mcp-server").
                  </DialogDescription>
                </DialogHeader>
                <div className="space-y-3 py-2">
                  <div className="space-y-2">
                    <Label>Key Name</Label>
                    <Input
                      value={keyName}
                      onChange={(e) => setKeyName(e.target.value)}
                      placeholder="default"
                    />
                  </div>
                </div>
                <DialogFooter>
                  <Button variant="outline" onClick={() => setCreateOpen(false)}>
                    Cancel
                  </Button>
                  <Button onClick={handleCreate} disabled={createKey.isPending}>
                    {createKey.isPending ? 'Creating...' : 'Create'}
                  </Button>
                </DialogFooter>
              </DialogContent>
            </Dialog>
          </div>
          )}
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        {!canSee && (
          <PermissionNote testId="api-keys-note">
            Your API keys are not shown. Seeing them needs{' '}
            <GrantName>{grantLabel('settings', 'profile', 'view')}</GrantName>.
          </PermissionNote>
        )}
        {canSee && !canManage && (
          <PermissionNote testId="api-keys-note">
            Creating, regenerating or revoking a key needs{' '}
            <GrantName>{grantLabel('settings', 'profile', 'edit')}</GrantName>.
          </PermissionNote>
        )}
        {newKey && (
          <NewKeyBanner keyData={newKey} onDismiss={() => setNewKey(null)} />
        )}

        {canSee && (
          <ApiKeysList
            keys={keys}
            isLoading={isLoading}
            canManage={canManage}
            revoking={revokeKey.isPending}
            onRevoke={handleRevoke}
          />
        )}

        {activeKeys.length > 0 && (
          <p className="text-xs text-muted-foreground">
            {activeKeys.length} active key{activeKeys.length !== 1 ? 's' : ''}
          </p>
        )}
      </CardContent>
    </Card>
  )
}

/** One's API keys, and the computers Council's hooks were installed on with them (HK-D11). */
function KeysAndComputers({ canSee, canManage }: Readonly<{ canSee: boolean; canManage: boolean }>) {
  return (
    <>
      <ApiKeysSection canSee={canSee} canManage={canManage} />
      {canSee && (
        <>
          <Separator />
          <MyComputersSection canManage={canManage} />
        </>
      )}
    </>
  )
}

export default function ProfilePage() {
  const { data: profile, isLoading } = useProfile()
  const { can } = usePermissions()
  const canSeeKeys = can('settings', 'profile', 'view')
  const canManageKeys = can('settings', 'profile', 'edit')

  if (isLoading) {
    return (
      <div className="flex items-center justify-center h-64">
        <LoadingSpinner />
      </div>
    )
  }

  return (
    <div className="space-y-6 p-6">
      {/* Header */}
      <div className="flex items-center gap-2">
        <User className="h-5 w-5" />
        <h1 className="text-2xl font-bold">Profile</h1>
      </div>

      {/* User info */}
      <Card>
        <CardHeader>
          <CardTitle className="text-lg">Account Information</CardTitle>
        </CardHeader>
        <CardContent>
          <div className="grid gap-4 sm:grid-cols-3">
            <div>
              <p className="text-xs font-medium text-muted-foreground uppercase tracking-wider mb-1">Name</p>
              <p className="font-medium">{profile?.name ?? '—'}</p>
            </div>
            <div>
              <p className="text-xs font-medium text-muted-foreground uppercase tracking-wider mb-1">Email</p>
              <p className="font-medium">{profile?.email ?? '—'}</p>
            </div>
            <div>
              <p className="text-xs font-medium text-muted-foreground uppercase tracking-wider mb-1">Role</p>
              <Badge variant={profile?.role === 'admin' ? 'default' : 'secondary'}>
                {profile?.role ?? 'user'}
              </Badge>
            </div>
          </div>
        </CardContent>
      </Card>

      <Separator />

      {/* Draft mode */}
      <DraftModeSection canChange={canManageKeys} />

      <Separator />

      {/* Context delivery (ADR-149) */}
      <ContextDeliverySection canChange={canManageKeys} />

      <Separator />

      {/* Change password */}
      <PasswordSection />

      <Separator />

      {/* API keys, and the computers the hooks were installed on with them */}
      <KeysAndComputers canSee={canSeeKeys} canManage={canManageKeys} />
    </div>
  )
}
