import { useMemo, useState } from 'react'
import { toast } from 'sonner'
import { Building2, ChevronDown, ChevronRight, LogIn } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent } from '@/components/ui/card'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { GrantName, PermissionNote } from '@/components/common/PermissionNote'
import { grantLabel } from '@/features/admin/roles/catalog'
import { cn } from '@/lib/utils'
import { usePermissions } from '@/features/auth/hooks/use-permissions'
import { useCompanies, useSwitchCompany } from '@/features/companies/api/use-companies'
import { extractApiError } from '@/lib/api-errors'
import { useAdminCompanies } from '@/features/admin/companies/api/use-admin-companies'
import { useUiExtension, type CompanyListing } from '@/app/extension'
import {
  useCompanyAdministration,
  type CompanyAdministration,
} from '../lib/use-company-administration'
import { CompanyUsersTable } from './CompanyUsersTable'
import { CompanyProjectsTable } from './CompanyProjectsTable'
import { RolesManagerDialog } from './RolesManagerDialog'
import { EnterpriseHint } from '@/features/editions/EnterpriseHint'

/** A company of the list; `status` is "active", "suspended", "deleted", or "" when unknown (a manager's view). */
interface CompanyRow extends CompanyListing {
  slug: string
}

/** Switching into a company: the call and whether it is in flight. */
function useEnterCompany(company: CompanyRow) {
  const switchCompany = useSwitchCompany()
  const enter = () =>
    switchCompany.mutate(company.id, {
      onSuccess: () => toast.success(`Entered ${company.name}`),
      onError: (err) => toast.error(extractApiError(err, 'Failed to switch company')),
    })
  return { enter, isPending: switchCompany.isPending }
}

function CompanyItem({
  company,
  isActive,
  canManageCompany,
  access,
}: Readonly<{
  company: CompanyRow
  isActive: boolean
  canManageCompany: boolean
  access: CompanyAdministration
}>) {
  const [expanded, setExpanded] = useState(false)
  const { enter, isPending } = useEnterCompany(company)
  const CompanyActions = useUiExtension().companyManagement?.CompanyActions

  return (
    <Card className={cn(isActive && 'ring-1 ring-primary')}>
      {/* The name keeps at least 12rem; when the row cannot also hold Roles / Enter / ⋯ beside
          it (a phone), the actions take the next line instead of running past the edge. */}
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 px-4 py-3">
        <button
          type="button"
          onClick={() => setExpanded((v) => !v)}
          className="flex min-w-0 flex-1 basis-48 items-center gap-2 text-left"
        >
          {expanded ? (
            <ChevronDown className="h-4 w-4 shrink-0 text-muted-foreground" />
          ) : (
            <ChevronRight className="h-4 w-4 shrink-0 text-muted-foreground" />
          )}
          <Building2 className="h-4 w-4 shrink-0 text-muted-foreground" />
          <span className="font-medium">{company.name}</span>
          {company.status === 'suspended' && (
            <Badge variant="destructive" className="text-[10px]">Suspended</Badge>
          )}
          {isActive && <Badge variant="outline" className="text-[10px]">Active</Badge>}
        </button>

        <RolesManagerDialog
          companyId={company.id}
          companyName={company.name}
          canEdit={access.canEdit}
        />
        {!isActive && (
          <Button
            variant="ghost" size="sm" className="h-7 gap-1.5 text-xs"
            onClick={enter} disabled={isPending}
            title="Switch into this company"
          >
            <LogIn className="h-3.5 w-3.5" />
            Enter
          </Button>
        )}
        {canManageCompany && CompanyActions && <CompanyActions company={company} />}
      </div>

      {expanded && (
        <CardContent className="space-y-4 border-t pt-4">
          {!access.canEdit && (
            <PermissionNote>
              You can see this company&apos;s users, roles and projects. Changing them needs{' '}
              <GrantName>{grantLabel('settings', 'user_management', 'edit')}</GrantName>.
            </PermissionNote>
          )}
          <CompanyUsersTable companyId={company.id} access={access} />
          <CompanyProjectsTable companyId={company.id} access={access} />
        </CardContent>
      )}
    </Card>
  )
}

/**
 * The page's title, and what creates a company beside it. A platform admin of the open build, who
 * would create one there in a paid build, hears where several companies are instead.
 */
function AccessHeader({ isPlatformAdmin }: { isPlatformAdmin: boolean }) {
  const { companyManagement } = useUiExtension()
  const CreateCompany = isPlatformAdmin ? companyManagement?.CreateCompany : undefined
  return (
    <div className="flex items-center justify-between">
      <div>
        <div className="flex items-center gap-2">
          <Building2 className="h-5 w-5" />
          <h1 className="text-2xl font-bold">Users &amp; Access</h1>
        </div>
        <p className="text-sm text-muted-foreground">
          {isPlatformAdmin
            ? 'Every company, its users and their roles.'
            : 'The companies whose users and roles you administer.'}
        </p>
        {isPlatformAdmin && <EnterpriseHint place="companies" />}
      </div>
      {CreateCompany && <CreateCompany />}
    </div>
  )
}

/**
 * Unified Users & Access screen (ADR-041). A single page: companies as an
 * expandable list, each company's users inline, and roles/Manager edited on the
 * user rows without navigating away. A platform admin sees every company; anyone
 * else sees the companies whose members they may read — the ones they manage, and
 * the active one when they hold `User Management · View` there (ADR-120,
 * `useCompanyAdministration`). Creating, suspending and deleting companies comes
 * from the build's extension (`UiExtension.companyManagement`, OC-5.3).
 */
export default function AccessPage() {
  const { isPlatformAdmin } = usePermissions()
  const administration = useCompanyAdministration()
  const { data: myCompanies, isLoading: myLoading } = useCompanies()
  const { data: adminCompanies, isLoading: adminLoading } = useAdminCompanies(isPlatformAdmin)
  const activeId = myCompanies?.active_company_id ?? ''

  const companies: CompanyRow[] = useMemo(() => {
    if (isPlatformAdmin) {
      return (adminCompanies?.companies ?? [])
        .filter((c) => c.status !== 'deleted')
        .map((c) => ({ id: c.id, name: c.name, slug: c.slug, status: c.status }))
    }
    return (myCompanies?.companies ?? [])
      .filter((c) => administration(c.id).canView)
      .map((c) => ({ id: c.id, name: c.name, slug: c.slug, status: 'active' }))
  }, [isPlatformAdmin, adminCompanies, myCompanies, administration])

  const isLoading = isPlatformAdmin ? adminLoading : myLoading

  return (
    <div className="space-y-6 p-6">
      <AccessHeader isPlatformAdmin={isPlatformAdmin} />

      {isLoading && (
        <div className="flex h-64 items-center justify-center">
          <LoadingSpinner />
        </div>
      )}
      {!isLoading && companies.length === 0 && (
        <Card>
          <CardContent className="py-10 text-center text-sm text-muted-foreground">
            {isPlatformAdmin ? 'No companies yet.' : 'You do not administer any company.'}
          </CardContent>
        </Card>
      )}
      {!isLoading && companies.length > 0 && (
        <div className="space-y-3">
          {companies.map((c) => (
            <CompanyItem
              key={c.id}
              company={c}
              isActive={c.id === activeId}
              canManageCompany={isPlatformAdmin}
              access={administration(c.id)}
            />
          ))}
        </div>
      )}
    </div>
  )
}
