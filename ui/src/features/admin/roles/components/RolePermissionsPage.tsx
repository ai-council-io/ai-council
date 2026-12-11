import axios from 'axios'
import { ArrowLeft, ShieldQuestion } from 'lucide-react'
import { Link, useParams, useSearchParams } from 'react-router'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { EmptyState } from '@/components/common/EmptyState'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { extractApiError } from '@/lib/api-errors'
import { useUiExtension, type CellEditor } from '@/app/extension'
import { EnterpriseHint } from '@/features/editions/EnterpriseHint'
import { useCompanies } from '@/features/companies/api/use-companies'
import { useCompanyMembers } from '@/features/companies/api/use-company-members'
import { useRoles, type RoleView } from '../api/use-roles'
import { grantState, useRolePermissions } from '../api/use-role-permissions'
import { useRoleMembers } from '../api/use-role-members'
import { MATRIX_SECTIONS, grantLabel, hasCell, projectRoleSections } from '../catalog'
import { useCompanyAdministration } from '@/features/admin/access/lib/use-company-administration'
import { GrantName, PermissionNote } from '@/components/common/PermissionNote'
import { PermissionCell } from './PermissionCell'

/**
 * A column this row has no grant for (a view-only feature's Edit, ADR-120). Not a
 * button and not the bordered square of "Not set": that one is a grant nobody has
 * decided yet, this one is a grant that does not exist, and the two must not be
 * mistaken for each other.
 */
function NoCell({ reason }: { reason: string }) {
  return (
    <span
      title={reason}
      aria-label={`No grant here: ${reason}`}
      className="inline-flex h-7 w-7 items-center justify-center text-xs text-muted-foreground/50 select-none"
    >
      n/a
    </span>
  )
}

function RoleMembersSection({
  companyId,
  roleId,
}: {
  companyId: string
  roleId: string
}) {
  const { data: roleMembers } = useRoleMembers(companyId, roleId)
  const { data: companyData } = useCompanyMembers(companyId)

  const assignedIds = roleMembers?.user_ids ?? []
  const companyMembers = companyData?.members ?? []
  const byId = new Map(companyMembers.map((m) => [m.user_id, m]))
  const labelOf = (userId: string) => {
    const m = byId.get(userId)
    return m?.email || m?.name || userId
  }

  // Read-only: assignment happens inline on the Users & Access screen (per user),
  // so here we only show who currently holds the role.
  return (
    <Card>
      <CardHeader className="flex flex-row items-center justify-between pb-3">
        <CardTitle className="text-base">Members</CardTitle>
        <Link
          to="/admin/access"
          className="text-xs text-muted-foreground hover:text-foreground"
        >
          Assign on Users &amp; Access →
        </Link>
      </CardHeader>
      <CardContent>
        {assignedIds.length === 0 ? (
          <p className="py-4 text-center text-sm text-muted-foreground">
            No users have this role yet.
          </p>
        ) : (
          <ul className="divide-y">
            {assignedIds.map((id) => (
              <li key={id} className="py-2 text-sm font-medium">
                {labelOf(id)}
              </li>
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  )
}

function BackToAccess() {
  return (
    <Link
      to="/admin/access"
      className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
    >
      <ArrowLeft className="h-4 w-4" />
      Users &amp; Access
    </Link>
  )
}

/**
 * What the page shows INSTEAD of the matrix when it cannot say what the role holds.
 *
 * The matrix is a claim — every cell states a grant. Drawn from a read that failed,
 * it says "Not set" everywhere: exactly the picture of a role that genuinely holds
 * nothing, and still clickable. Observed 2026-09-21: a role id outside the selected
 * company rendered as a role named "Role" with every cell Not set, while the gateway
 * had answered 404 "Role not found".
 */
function RoleUnavailable({
  title,
  description,
  onRetry,
}: {
  title: string
  description: string
  onRetry?: () => void
}) {
  return (
    <div className="space-y-6 p-6">
      <BackToAccess />
      <EmptyState
        compact
        icon={<ShieldQuestion className="h-10 w-10" />}
        title={title}
        description={description}
        action={
          onRetry && (
            <Button size="sm" variant="outline" onClick={onRetry}>
              Retry
            </Button>
          )
        }
      />
    </div>
  )
}

/** The line under the role's name: what the matrix says, and how it is changed when it can be. */
function matrixHint(isSystem: boolean, projectScoped: boolean, editable: boolean): string {
  if (isSystem) return 'System role — permissions are fixed and shown read-only.'
  const scope = projectScoped ? 'Project role — grants apply only to this project. ' : ''
  if (!editable) return `${scope}Any Deny wins over an Allow.`
  return `${scope}Click a cell to cycle Not set → Allow → Deny. Any Deny wins over an Allow.`
}

/**
 * The role's name and what its matrix says. One who may change grants also hears where custom roles
 * are: the open build has none, and a paid build's hint is empty.
 */
function RoleHeader({ role, editable, canEdit }: { role: RoleView; editable: boolean; canEdit: boolean }) {
  const isSystem = Boolean(role.is_system)
  return (
    <div className="space-y-1">
      <BackToAccess />
      <div className="flex items-center gap-2">
        <h1 className="text-2xl font-bold">{role.name}</h1>
        {isSystem && <Badge variant="secondary" className="text-[10px]">System</Badge>}
      </div>
      <p className="text-sm text-muted-foreground">
        {matrixHint(isSystem, Boolean(role.project_id), editable)}
      </p>
      {canEdit && <EnterpriseHint place="roles" />}
    </div>
  )
}

/** The open build's cell editor: none, so the matrix only shows the grants. */
function useNoCellEditor(): CellEditor | undefined {
  return undefined
}

export default function RolePermissionsPage() {
  const { roleId = '' } = useParams()
  const [searchParams] = useSearchParams()
  const companiesQuery = useCompanies()
  const companies = companiesQuery.data
  // Prefer an explicit ?company_id= (arrived from the Access screen managing a
  // possibly non-active company); fall back to the active company.
  const companyId = searchParams.get('company_id') || companies?.active_company_id || ''
  const companyName = companies?.companies.find((c) => c.id === companyId)?.name

  const roles = useRoles(companyId)
  const role = roles.data?.roles.find((r) => r.id === roleId)

  const grants = useRolePermissions(companyId, roleId)
  // The extension is fixed when the UI starts (`startUi`), so this is the same hook on every render.
  const useCellEditor = useUiExtension().roleEditing?.useCellEditor ?? useNoCellEditor
  const editCell = useCellEditor(companyId, roleId)
  // `User Management · View` opens this page; changing a cell is `· Edit` (ADR-120).
  const access = useCompanyAdministration()(companyId)

  const isSystem = Boolean(role?.is_system)
  const edit = isSystem || !access.canEdit ? undefined : editCell
  const perms = grants.data?.permissions ?? []
  // A project-scoped role (project_id set) only exposes that project's features,
  // scoped to it; a global role gets the full company-wide matrix.
  const sections = role?.project_id
    ? projectRoleSections(role.project_id)
    : MATRIX_SECTIONS

  const spinner = (
    <div className="flex h-64 items-center justify-center">
      <LoadingSpinner />
    </div>
  )

  if (!companyId) {
    if (companiesQuery.isPending) return spinner
    return (
      <RoleUnavailable
        title="No company selected"
        description="A role belongs to one company. Open it from Users & Access, which names the company."
      />
    )
  }

  // Nothing is drawn until BOTH reads have answered: the role says whether the
  // matrix is editable at all (a system role is read-only) and which scope its
  // cells address; the grants say what each cell holds.
  if (roles.isPending || grants.isPending) return spinner

  const failure = grants.error ?? roles.error
  const notFound = axios.isAxiosError(failure) && failure.response?.status === 404
  if (failure && !notFound) {
    return (
      <RoleUnavailable
        title="Could not load this role"
        description={extractApiError(failure, 'The role and its grants could not be read.')}
        onRetry={() => {
          void roles.refetch()
          void grants.refetch()
        }}
      />
    )
  }
  if (notFound || !role) {
    // The gateway answers 404 for a role outside the company it was asked about,
    // and the company's own list does not carry a deleted one — both mean there is
    // no role here to edit. The 404 wins even when the list still names the role:
    // the two reads are separate requests, and only the grants read speaks for
    // what the cells would claim.
    return (
      <RoleUnavailable
        title="Role not found"
        description={`${companyName ?? 'The selected company'} has no role with this id. It may have been deleted, or it belongs to another company.`}
      />
    )
  }

  return (
    <div className="space-y-6 p-6">
      <RoleHeader role={role} editable={edit !== undefined} canEdit={access.canEdit} />

      {editCell && !isSystem && !access.canEdit && (
        <PermissionNote>
          You can see this role&apos;s permissions. Changing them needs{' '}
          <GrantName>{grantLabel('settings', 'user_management', 'edit')}</GrantName>.
        </PermissionNote>
      )}

      {sections.map((section) => (
        <Card key={section.title}>
          <CardHeader className="pb-3">
            <CardTitle className="text-base">{section.title}</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b text-left">
                    <th className="pb-2 font-medium text-muted-foreground">Feature</th>
                    {section.actions.map((a) => (
                      <th
                        key={a.key}
                        className="w-20 pb-2 text-center font-medium text-muted-foreground"
                      >
                        {a.label}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {section.features.map((f) => (
                    <tr key={f.key} className="border-b last:border-0">
                      <td className="py-2">
                        <span className="font-medium">{f.label}</span>
                        {f.note && (
                          <span className="block text-xs text-muted-foreground">{f.note}</span>
                        )}
                      </td>
                      {section.actions.map((a) => {
                        if (!hasCell(f, a.key)) {
                          return (
                            <td key={a.key} className="py-2 text-center">
                              <NoCell reason={f.viewOnly ?? ''} />
                            </td>
                          )
                        }
                        const cell = {
                          resource_type: section.resourceType,
                          scope_id: section.scopeId,
                          feature: f.key,
                          action: a.key,
                        }
                        const s = grantState(perms, cell)
                        return (
                          <td key={a.key} className="py-2 text-center">
                            <div className="flex justify-center">
                              <PermissionCell
                                state={s}
                                onCycle={edit && (() => edit(cell, s))}
                              />
                            </div>
                          </td>
                        )
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </CardContent>
        </Card>
      ))}

      {/* Role membership — editable even for system roles (you assign users to
          Full Access; only the permission matrix is read-only there). */}
      {companyId && roleId && (
        <RoleMembersSection companyId={companyId} roleId={roleId} />
      )}
    </div>
  )
}
