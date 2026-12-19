/**
 * What a paid build adds to the UI: the UI's extension contract (ADR-230).
 *
 * `startUi(extension)` (`app/start.tsx`) is the one entry point. The open build passes `openUi`;
 * a paid build has an entry point of its own that passes its extension, and the open tree never
 * names it. `openUi` is the open UI: no gate before sign-in, no routes, no settings items.
 *
 * What this does not do: change what the server allows. A page an extension adds answers to the
 * same API and the same grants as every other page; hiding its menu item hides only the item.
 */
import { createContext, useContext, type ComponentType, type ReactNode } from 'react'
import type { LucideIcon } from 'lucide-react'
import type { RouteObject } from 'react-router'
import type { ForgeConnection, ForgeProvider } from '@/types/api'
import type { ForgeProviderKey } from '@/lib/forge-providers'
import type { TicketProviderSpec } from '@/features/tickets/api/ticket-providers'
import type { RoleView } from '@/features/admin/roles/api/use-roles'
import type { CellState, PermissionKey } from '@/features/admin/roles/api/use-role-permissions'
import type { CompanyAdminView } from '@/features/admin/companies/api/use-admin-companies'
import type { SettingsGroupId } from '@/features/projects/settings/sections'
import type { HintPlace } from '@/features/editions/catalog'

/** One entry of the account menu's settings links. */
export interface SettingsItem {
  path: string
  label: string
  icon: LucideIcon
  /** The grant that shows the item, as `can(resourceType, feature, action)` reads it. */
  permission: readonly [resourceType: string, feature: string, action: string]
}

/** What Settings → Git Forges hands every forge card it draws. */
export interface ForgeCardProps {
  /** The person's connection to this forge; undefined while there is none. */
  connection: ForgeConnection | undefined
  /** Whether a disconnect of this forge is in flight. */
  isPending: boolean
  onDisconnect: (vars: { provider: ForgeProvider; installation_id?: string }) => void
}

/** A card of Settings → Git Forges for a forge the open UI has no card for. */
export interface ForgeCard {
  /** The forge's key in the shared list; the card is drawn only when the server names it. */
  provider: ForgeProviderKey
  Card: ComponentType<ForgeCardProps>
}

/** What a ticket's text is shown with: the text in its tracker's own format. */
export interface TicketTextProps {
  text: string
  projectId: string
  externalId: string
  /** The ticket's own attachments: the only images its text may show. */
  attachmentFilenames: string[]
  className?: string
}

export type TicketTextFormat = TicketProviderSpec['textFormat']

/** Changes one grant of a role, given what the cell shows now. */
export type CellEditor = (cell: PermissionKey, current: CellState) => void

/**
 * The controls that create, delete and change a company's own roles, each placed where the open
 * UI shows roles and grants. The open UI has the built-in roles only and none of these: it lists
 * roles, shows their matrices read-only and assigns roles to people.
 */
export interface RoleEditing {
  /** Above a company's list of roles: creates a role of that company. */
  CreateRole: ComponentType<{ companyId: string }>
  /** On the row of a role that is not a system role: deletes it. */
  DeleteRole: ComponentType<{ companyId: string; role: RoleView }>
  /** On a project's row of a company's projects: creates a role for that project. */
  CreateProjectRole: ComponentType<{
    companyId: string
    projectId: string
    projectName: string
    existing: RoleView[]
  }>
  /** In a machine's Access dialog: the company's roles and their grants on that machine. */
  VmRoleGrants: ComponentType<{ vmId: string }>
  /**
   * The matrix page's editor of a role's grants, called once per render of that page. The page
   * offers it only to a person who may edit, and never on a system role.
   */
  useCellEditor: (companyId: string, roleId: string) => CellEditor
}

/** A company as a row of Users & Access shows it to a platform admin. */
export type CompanyListing = Pick<CompanyAdminView, 'id' | 'name' | 'status'>

/**
 * The controls that make a list of companies out of the installation's one company, each placed
 * where Users & Access shows companies to a platform admin. The open UI has neither: it lists the
 * companies there are and administers their users and roles.
 */
export interface CompanyManagement {
  /** Beside the page's title: creates a company. */
  CreateCompany: ComponentType
  /** On a company's row: suspends, reactivates or deletes it. */
  CompanyActions: ComponentType<{ company: CompanyListing }>
}

/**
 * A section of a project's settings that the open UI does not have. One object feeds the three
 * places a section appears: its row in the settings nav (in its group, after the open sections
 * there), its route `/projects/:id/settings/<id>`, and its name in the breadcrumb trail.
 */
export interface ProjectSettingsSection {
  /** The URL segment; it must not be one of the open sections' ids. */
  id: string
  label: string
  /** One line saying what the section governs: the nav item's tooltip. */
  description: string
  icon: LucideIcon
  group: SettingsGroupId
  /** What the route renders; it reads the project through `useProjectSettingsContext()`. */
  element: ReactNode
}

/**
 * What the build says about AI Council's editions (OC-D27): the one-line hint placed where a paid
 * feature would be, and the page Settings → Editions. The open build's own say what Enterprise adds;
 * a paid build has every feature, so it replaces them.
 */
export interface EditionsUi {
  /** The build's edition, as the account menu labels it beside Editions. */
  name: string
  Hint: ComponentType<{ place: HintPlace }>
  Page: ComponentType
}

/**
 * A page an extension adds to a project's navigation, beside the open pages. It is drawn only for a
 * caller holding the grant it names, and its name is the breadcrumb trail's word for that page.
 */
export interface ProjectNavItem {
  /** The URL segment under `/projects/:id` (`/probe` draws `/projects/:id/probe`); not an open page's. */
  path: string
  label: string
  icon: LucideIcon
  /** Open project page before which this item appears. Defaults to Settings. */
  beforePath?: string
  /** Other project paths that select this item, with their own breadcrumb labels. */
  relatedPages?: Readonly<Record<string, string>>
  /** The grant that shows the item, as `canOnProject(project, feature, action)` reads it. */
  permission: readonly [feature: string, action: string]
}

export interface UiExtension {
  /**
   * Wraps the whole app inside its providers, before sign-in and before the shared-link view:
   * it renders its children, or something in their place (a lock screen).
   */
  Gate?: ComponentType<{ children: ReactNode }>
  /** Routes under the dashboard shell, after the open ones. */
  routes?: RouteObject[]
  /** Items an extension adds to a project's navigation. */
  projectNavItems?: ProjectNavItem[]
  /** Settings links of the account menu, after the open ones that sit above Users & Access. */
  settingsItems?: SettingsItem[]
  /** Settings → Git Forges cards after the open ones, each drawn only for a forge the server names. */
  forgeCards?: ForgeCard[]
  /**
   * How ticket text of a format the open UI does not read is shown. Without one, the text is shown
   * as it came, escaped and without its markup.
   */
  ticketTextRenderers?: Partial<Record<TicketTextFormat, ComponentType<TicketTextProps>>>
  /** Creating, deleting and changing a company's own roles. Without it, roles are read-only. */
  roleEditing?: RoleEditing
  /** Creating, suspending and deleting companies. Without it, the list of companies is read-only. */
  companyManagement?: CompanyManagement
  /** Project settings sections after the open ones of their group. */
  projectSettingsSections?: ProjectSettingsSection[]
  /** The editions hint and page in place of the open ones. */
  editions?: EditionsUi
}

export const openUi: UiExtension = {}

const UiExtensionContext = createContext<UiExtension>(openUi)

export const UiExtensionProvider = UiExtensionContext.Provider

/** The extension the app was started with; `openUi` under a tree nobody started. */
export function useUiExtension(): UiExtension {
  return useContext(UiExtensionContext)
}

/** Role editing for a person who may edit roles; undefined for anyone else, or in a build without it. */
export function useRoleEditing(mayEdit: boolean): RoleEditing | undefined {
  const { roleEditing } = useUiExtension()
  return mayEdit ? roleEditing : undefined
}
