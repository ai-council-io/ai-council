/**
 * Client mirror of the authz permission catalog (authz_service/catalog.py,
 * ADR-041). Drives the permission-matrix rows/columns. The two are held
 * together by tests/unit/test_authz_service/test_catalog_mirror.py, cell by
 * cell — the matrix only shows cells the lattice understands.
 */

export interface MatrixFeature {
  key: string
  label: string
  /**
   * Set when the feature has something to read and nothing a role may be given
   * to change (VIEW_ONLY_FEATURES in authz_service/catalog.py, ADR-120): the
   * row has its `view` cell only, and this says why the others are absent.
   */
  viewOnly?: string
  /**
   * What holding this row hands out that its name does not say, shown under the
   * label where the grant is given (ADR-120). Not a reason a cell is absent —
   * that is `viewOnly`.
   */
  note?: string
}

export interface MatrixSection {
  title: string
  resourceType: 'project_feature' | 'settings' | 'project_create'
  scopeId: string
  actions: { key: string; label: string }[]
  features: MatrixFeature[]
}

/** Whether the matrix has a cell — a grant a role can hold — for this row and column. */
export function hasCell(feature: MatrixFeature, action: string): boolean {
  return !feature.viewOnly || action === 'view'
}

/** Every grant the sections can show, as `resource_type:feature:action`. */
export function sectionGrants(sections: MatrixSection[]): string[] {
  return sections.flatMap((section) =>
    section.features.flatMap((f) =>
      section.actions
        .filter((a) => hasCell(f, a.key))
        .map((a) => `${section.resourceType}:${f.key}:${a.key}`),
    ),
  )
}

// Installation-wide settings: changing them stays with the platform admin.
const INSTALLATION_WIDE = 'Installation-wide — only the platform admin changes it'

const PROJECT_FEATURES: MatrixFeature[] = [
  { key: 'code', label: 'Code' },
  // The entity graph and the branch list (and the agent's dependency graph).
  { key: 'graph', label: 'Graph & Branches' },
  { key: 'quality', label: 'Quality' },
  { key: 'compliance', label: 'Compliance', viewOnly: 'Compliance only reads — there is nothing to edit' },
  { key: 'conventions', label: 'Conventions' },
  { key: 'knowledge', label: 'Knowledge' },
  { key: 'tickets', label: 'Tickets' },
  { key: 'chat', label: 'AI Chat' },
  // Project configuration (/projects/:id/settings). `view` opens the page,
  // `edit` grants the mutations the owner would otherwise be alone in making.
  { key: 'settings', label: 'Project Settings' },
  // Automatic code review. `view` reads the findings; starting a run and
  // publishing to the forge are its own actions, in the section below.
  { key: 'review', label: 'Code Review' },
]

const SETTINGS_FEATURES: MatrixFeature[] = [
  { key: 'profile', label: 'Profile' },
  { key: 'forges', label: 'Git Forges' },
  { key: 'vms', label: 'Developer VMs' },
  { key: 'backends', label: 'AI Backends', viewOnly: INSTALLATION_WIDE },
  { key: 'license', label: 'License', viewOnly: INSTALLATION_WIDE },
  {
    key: 'user_management',
    label: 'User Management',
    // enforce_user_management: Edit builds roles and assigns them, the holder's own included.
    note: 'Whoever holds Edit can give themselves any role in this company',
  },
  // Despite the key, this is NOT the (now removed) admin providers page —
  // that was always require_admin. Since ADR-041 it gates a user's OWN forge
  // OAuth application, i.e. whether they can use forges at all.
  { key: 'forge_providers', label: 'Own Forge App' },
  { key: 'analysis_sources', label: 'Analysis Sources', viewOnly: INSTALLATION_WIDE },
  { key: 'document_sources', label: 'Document Sources' },
  { key: 'ticket_sources', label: 'Ticket Sources' },
]

const PROJECT_CREATE_SOURCES = [
  { key: 'disk', label: 'From Disk' },
  { key: 'forge', label: 'From Forge' },
]

const VIEW_EDIT = [
  { key: 'view', label: 'View' },
  { key: 'edit', label: 'Edit' },
]

/**
 * ADR-050. `operate` applies to the `chat` feature only, so it gets its own
 * section rather than a column in the uniform view/edit grid — a `code:operate`
 * cell would mean nothing. Mirrors FEATURE_ACTIONS in authz_service/catalog.py.
 */
const CHAT_OPERATE_SECTION = (scopeId: string): MatrixSection => ({
  title: 'AI Chat mode',
  resourceType: 'project_feature',
  scopeId,
  actions: [{ key: 'operate', label: 'Operator' }],
  features: [{ key: 'chat', label: 'Remote writes & downloads' }],
})

/**
 * AF-123. Exporting the knowledge bundle *including other people's private
 * drafts* — the one surface that hands one person's unpublished notes to
 * another. It exists for whole-project migration, where withholding them would
 * silently leave everybody's notebooks behind. Its own section for the same
 * reason as `operate`: `code:export_drafts` would be a meaningless cell.
 * Mirrors FEATURE_ACTIONS in authz_service/catalog.py.
 */
const KNOWLEDGE_EXPORT_DRAFTS_SECTION = (scopeId: string): MatrixSection => ({
  title: 'Knowledge export',
  resourceType: 'project_feature',
  scopeId,
  actions: [{ key: 'export_drafts', label: 'Include all drafts' }],
  features: [{ key: 'knowledge', label: "Export other users' private drafts" }],
})

/**
 * Starting a review spends model time, publishing writes into somebody else's
 * merge request, and marking a finding "not an issue" changes what everyone
 * reads about a change (ADR-162) — none is "viewing review harder", so each is
 * separately grantable. Its own section for the same reason as `operate`: a
 * `code:run` cell would mean nothing. Mirrors FEATURE_ACTIONS in
 * authz_service/catalog.py.
 */
const REVIEW_ACTIONS_SECTION = (scopeId: string): MatrixSection => ({
  title: 'Code review actions',
  resourceType: 'project_feature',
  scopeId,
  actions: [
    { key: 'run', label: 'Start a run' },
    { key: 'publish', label: 'Publish to the merge request' },
    { key: 'dismiss', label: 'Mark a finding as not an issue' },
  ],
  features: [{ key: 'review', label: 'Review a change against the conventions' }],
})

export const MATRIX_SECTIONS: MatrixSection[] = [
  {
    title: 'Project features',
    resourceType: 'project_feature',
    // Wildcard scope: the grant applies to every project in the company.
    scopeId: '*',
    actions: VIEW_EDIT,
    features: PROJECT_FEATURES,
  },
  CHAT_OPERATE_SECTION('*'),
  KNOWLEDGE_EXPORT_DRAFTS_SECTION('*'),
  REVIEW_ACTIONS_SECTION('*'),
  {
    title: 'Settings',
    resourceType: 'settings',
    scopeId: '',
    actions: VIEW_EDIT,
    features: SETTINGS_FEATURES,
  },
  {
    title: 'Create projects',
    resourceType: 'project_create',
    scopeId: '',
    actions: [{ key: 'create', label: 'Create' }],
    features: PROJECT_CREATE_SOURCES,
  },
]

/**
 * A grant as the matrix names it — `Row · Column`, e.g. `AI Chat · Edit` — for a
 * screen that explains what the reader may not do (ADR-120), so the member asks
 * for exactly the cell an administrator will find. Throws on a key the matrix
 * does not draw: a note naming a grant nobody can give is the same dead end as
 * the control it explains.
 */
export function grantLabel(resourceType: string, feature: string, action: string): string {
  for (const section of MATRIX_SECTIONS) {
    if (section.resourceType !== resourceType) continue
    const row = section.features.find((f) => f.key === feature)
    const column = section.actions.find((a) => a.key === action)
    if (row && column && hasCell(row, column.key)) return `${row.label} · ${column.label}`
  }
  throw new Error(`The role matrix draws no ${resourceType}:${feature}:${action} cell`)
}

/**
 * Matrix for a project-scoped role (ADR-041 phase 6.2): only the per-project features,
 * scoped to that single project. A role tied to a project controls what its
 * members can do *inside that project*; company-wide concerns (settings, create
 * projects) belong to global roles, not project roles.
 */
export function projectRoleSections(projectId: string): MatrixSection[] {
  return [
    {
      title: 'Project features',
      resourceType: 'project_feature',
      scopeId: projectId,
      actions: VIEW_EDIT,
      features: PROJECT_FEATURES,
    },
    CHAT_OPERATE_SECTION(projectId),
    KNOWLEDGE_EXPORT_DRAFTS_SECTION(projectId),
    REVIEW_ACTIONS_SECTION(projectId),
  ]
}
