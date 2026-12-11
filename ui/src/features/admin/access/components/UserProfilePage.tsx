import { useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router'
import { toast } from 'sonner'
import {
  ArrowLeft,
  Eye,
  EyeOff,
  Lock,
  Pause,
  Play,
  ShieldCheck,
  User as UserIcon,
} from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Separator } from '@/components/ui/separator'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { GrantName, PermissionNote } from '@/components/common/PermissionNote'
import { grantLabel } from '@/features/admin/roles/catalog'
import { usePermissions } from '@/features/auth/hooks/use-permissions'
import { useCompanies } from '@/features/companies/api/use-companies'
import {
  useCompanyMembers,
  useSetMemberPassword,
  useUpdateMember,
} from '@/features/companies/api/use-company-members'
import { useRoles } from '@/features/admin/roles/api/use-roles'
import { extractApiError } from '@/lib/api-errors'
import { useAdminUser, useUpdateAdminUser } from '../api/use-admin-user'
import { useCompanyAdministration } from '../lib/use-company-administration'
import { UserRoleChips } from './UserRoleChips'
import { MemberContextDeliveryCard } from './MemberContextDeliveryCard'

const MIN_PASSWORD_LENGTH = 8

function formatDate(iso: string | null | undefined): string {
  if (!iso) return '—'
  return new Date(iso).toLocaleDateString(undefined, {
    year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
  })
}

function ResetPasswordCard({
  companyId,
  userId,
  label,
}: Readonly<{
  companyId: string
  userId: string
  label: string
}>) {
  const setPassword = useSetMemberPassword(companyId)
  const [pw, setPw] = useState('')
  const [confirm, setConfirm] = useState('')
  const [show, setShow] = useState(false)

  const tooShort = pw.length > 0 && pw.length < MIN_PASSWORD_LENGTH
  const mismatch = confirm.length > 0 && pw !== confirm
  const canSubmit =
    pw.length >= MIN_PASSWORD_LENGTH && pw === confirm && !setPassword.isPending

  const submit = (e: React.FormEvent) => {
    e.preventDefault()
    setPassword.mutate(
      { userId, newPassword: pw },
      {
        onSuccess: () => {
          toast.success(`Password reset for ${label}`)
          setPw('')
          setConfirm('')
        },
        onError: (err) => toast.error(extractApiError(err, 'Failed to reset password')),
      },
    )
  }

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center gap-2">
          <Lock className="h-5 w-5 text-muted-foreground" />
          <CardTitle className="text-lg">Reset password</CardTitle>
        </div>
        <p className="text-sm text-muted-foreground">
          Set a new password directly — the current one is not required. Share it
          with the user over a trusted channel. One password serves every company
          the account belongs to, so an account that is also in another company is
          reset by a platform admin only.
        </p>
      </CardHeader>
      <CardContent>
        <form onSubmit={submit} className="max-w-md space-y-4">
          <div className="space-y-2">
            <Label htmlFor="new-pw">New password</Label>
            <div className="relative">
              <Input
                id="new-pw"
                type={show ? 'text' : 'password'}
                value={pw}
                onChange={(e) => setPw(e.target.value)}
                autoComplete="new-password"
              />
              <button
                type="button"
                className="absolute right-2 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
                onClick={() => setShow((v) => !v)}
                tabIndex={-1}
              >
                {show ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
              </button>
            </div>
            {tooShort && (
              <p className="text-xs text-destructive">
                Must be at least {MIN_PASSWORD_LENGTH} characters
              </p>
            )}
          </div>
          <div className="space-y-2">
            <Label htmlFor="confirm-pw">Confirm new password</Label>
            <Input
              id="confirm-pw"
              type="password"
              value={confirm}
              onChange={(e) => setConfirm(e.target.value)}
              autoComplete="new-password"
            />
            {mismatch && <p className="text-xs text-destructive">Passwords do not match</p>}
          </div>
          <Button type="submit" size="sm" disabled={!canSubmit}>
            {setPassword.isPending ? 'Resetting…' : 'Reset password'}
          </Button>
        </form>
      </CardContent>
    </Card>
  )
}

/**
 * Admin/manager view of a single user, opened from a user row on the Users &
 * Access screen. Shows the account, the user's roles in this company (editable
 * inline), and the admin actions the old global user page carried — reset
 * password and suspend/activate. Platform admins also see global fields (role,
 * last login) and can toggle the account globally.
 *
 * The actions follow the gateway (ADR-120): `User Management · Edit` resets and
 * suspends a member, and a member who manages the company is acted on only by a
 * manager. Where the reader may not act, one note says who may instead.
 */
export default function UserProfilePage() {
  const { userId = '' } = useParams()
  const [searchParams] = useSearchParams()
  const { isPlatformAdmin } = usePermissions()
  const { data: companies } = useCompanies()
  const companyId = searchParams.get('company_id') || companies?.active_company_id || ''

  const access = useCompanyAdministration()(companyId)
  const { data: membersData, isLoading } = useCompanyMembers(companyId)
  const { data: rolesData } = useRoles(companyId)
  const { data: adminUser } = useAdminUser(userId, isPlatformAdmin)
  const updateMember = useUpdateMember(companyId)
  const updateAdminUser = useUpdateAdminUser(userId)

  const member = membersData?.members.find((m) => m.user_id === userId)
  const roles = rolesData?.roles ?? []

  const label = member?.email || adminUser?.email || userId
  const suspended = member?.status === 'suspended'
  const mayAct = access.canEdit && (access.isManager || !member?.is_company_manager)

  const toggleSuspend = () =>
    updateMember.mutate(
      { userId, status: suspended ? 'active' : 'suspended' },
      {
        onSuccess: () => toast.success(suspended ? 'User activated' : 'User suspended'),
        onError: (err) => toast.error(extractApiError(err, 'Failed to update status')),
      },
    )

  const toggleGlobalActive = () => {
    if (!adminUser) return
    updateAdminUser.mutate(
      { is_active: !adminUser.is_active },
      {
        onSuccess: () =>
          toast.success(adminUser.is_active ? 'Account disabled' : 'Account enabled'),
        onError: (err) => toast.error(extractApiError(err, 'Failed to update account')),
      },
    )
  }

  if (isLoading) {
    return (
      <div className="flex h-64 items-center justify-center">
        <LoadingSpinner />
      </div>
    )
  }

  if (!member && !adminUser) {
    return (
      <div className="space-y-4 p-6">
        <Link
          to="/admin/access"
          className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
        >
          <ArrowLeft className="h-4 w-4" />
          Users &amp; Access
        </Link>
        <Card>
          <CardContent className="py-10 text-center text-sm text-muted-foreground">
            User not found in this company.
          </CardContent>
        </Card>
      </div>
    )
  }

  const name = member?.name || adminUser?.name || ''

  return (
    <div className="space-y-6 p-6">
      {/* Header */}
      <div className="space-y-1">
        <Link
          to="/admin/access"
          className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
        >
          <ArrowLeft className="h-4 w-4" />
          Users &amp; Access
        </Link>
        <div className="flex items-center gap-2">
          <UserIcon className="h-5 w-5" />
          <h1 className="text-2xl font-bold">{label}</h1>
          {member?.is_company_manager && (
            <Badge variant="default" className="gap-1 text-xs">
              <ShieldCheck className="h-3 w-3" />
              Manager
            </Badge>
          )}
        </div>
      </div>

      {/* Account information */}
      <Card>
        <CardHeader>
          <CardTitle className="text-lg">Account information</CardTitle>
        </CardHeader>
        <CardContent>
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <div>
              <p className="mb-1 text-xs font-medium uppercase tracking-wider text-muted-foreground">Email</p>
              <p className="font-medium">{member?.email || adminUser?.email || '—'}</p>
            </div>
            <div>
              <p className="mb-1 text-xs font-medium uppercase tracking-wider text-muted-foreground">Name</p>
              <p className="font-medium">{name || '—'}</p>
            </div>
            <div>
              <p className="mb-1 text-xs font-medium uppercase tracking-wider text-muted-foreground">
                Status in company
              </p>
              {suspended ? (
                <Badge variant="destructive" className="text-xs">Suspended</Badge>
              ) : (
                <Badge className="bg-emerald-600 text-xs hover:bg-emerald-600">Active</Badge>
              )}
            </div>
            {isPlatformAdmin && adminUser && (
              <>
                <div>
                  <p className="mb-1 text-xs font-medium uppercase tracking-wider text-muted-foreground">Platform role</p>
                  <Badge variant={adminUser.role === 'admin' ? 'default' : 'secondary'} className="text-xs">
                    {adminUser.role}
                  </Badge>
                </div>
                <div>
                  <p className="mb-1 text-xs font-medium uppercase tracking-wider text-muted-foreground">Last login</p>
                  <p className="text-sm">{formatDate(adminUser.last_login_at)}</p>
                </div>
                <div>
                  <p className="mb-1 text-xs font-medium uppercase tracking-wider text-muted-foreground">Account</p>
                  {adminUser.is_active ? (
                    <Badge className="bg-emerald-600 text-xs hover:bg-emerald-600">Enabled</Badge>
                  ) : (
                    <Badge variant="destructive" className="text-xs">Disabled</Badge>
                  )}
                </div>
              </>
            )}
          </div>
        </CardContent>
      </Card>

      {/* Roles in this company */}
      {member && (
        <Card>
          <CardHeader>
            <CardTitle className="text-lg">Roles in this company</CardTitle>
            <p className="text-sm text-muted-foreground">
              Roles decide which projects the user sees and what they can do.
              Managers have full access to every project.
            </p>
          </CardHeader>
          <CardContent>
            <UserRoleChips
              companyId={companyId}
              member={member}
              roles={roles}
              editable={access.canEdit}
            />
          </CardContent>
        </Card>
      )}

      {/* Context delivery (ADR-149) — keyed by member: an unsaved edit belongs to its person. */}
      {member && (
        <MemberContextDeliveryCard
          key={`${companyId}:${userId}`}
          companyId={companyId}
          userId={userId}
          label={label}
          canView={access.canView}
          canEdit={access.canEdit}
          targetIsManagerOutOfReach={Boolean(member.is_company_manager) && !access.isManager}
        />
      )}

      <Separator />

      {mayAct ? (
        <ResetPasswordCard companyId={companyId} userId={userId} label={label} />
      ) : (
        <PermissionNote>
          {access.canEdit ? (
            <>
              {label} manages this company: only a company manager resets their password
              or suspends them.
            </>
          ) : (
            <>
              Resetting a password or suspending a member needs{' '}
              <GrantName>{grantLabel('settings', 'user_management', 'edit')}</GrantName>.
            </>
          )}
        </PermissionNote>
      )}

      <Separator />

      {/* Status actions — the card only when it holds one. */}
      {((member && mayAct) || (isPlatformAdmin && adminUser)) && (
      <Card>
        <CardHeader>
          <CardTitle className="text-lg">Access</CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          {member && mayAct && (
            <div className="flex items-center justify-between gap-4 max-w-2xl">
              <div>
                <p className="text-sm font-medium">
                  {suspended ? 'Suspended in this company' : 'Active in this company'}
                </p>
                <p className="text-sm text-muted-foreground">
                  Suspending freezes this user's access to this company only.
                </p>
              </div>
              <Button
                variant="outline" size="sm" onClick={toggleSuspend}
                disabled={updateMember.isPending}
              >
                {suspended ? <Play className="mr-1.5 h-4 w-4" /> : <Pause className="mr-1.5 h-4 w-4" />}
                {suspended ? 'Activate' : 'Suspend'}
              </Button>
            </div>
          )}
          {isPlatformAdmin && adminUser && (
            <div className="flex items-center justify-between gap-4 max-w-2xl border-t pt-4">
              <div>
                <p className="text-sm font-medium">
                  {adminUser.is_active ? 'Account enabled' : 'Account disabled'}
                </p>
                <p className="text-sm text-muted-foreground">
                  Disabling blocks sign-in everywhere, across all companies.
                </p>
              </div>
              <Button
                variant="outline" size="sm" onClick={toggleGlobalActive}
                disabled={updateAdminUser.isPending}
              >
                {adminUser.is_active ? 'Disable account' : 'Enable account'}
              </Button>
            </div>
          )}
        </CardContent>
      </Card>
      )}
    </div>
  )
}
