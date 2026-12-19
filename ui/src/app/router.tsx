import { Navigate, type RouteObject } from 'react-router'
import type { ProjectSettingsSection, UiExtension } from './extension'
import { lazy } from 'react'
import { DashboardLayout } from '@/components/layouts/DashboardLayout'
import { SuspenseWrapper } from '@/app/SuspenseWrapper'
import { NotFoundPage, RouteErrorPage } from '@/app/RouteErrorPage'
import { RequirePermission, RequireProjectFeature } from '@/app/RequirePermission'

const DashboardPage = lazy(() => import('@/features/dashboard/components/DashboardPage'))
const ProjectDetailPage = lazy(() => import('@/features/projects/components/ProjectDetailPage'))
const AnalysisProgressPage = lazy(
  () => import('@/features/analysis/components/AnalysisProgressPage'),
)
const ProjectSettingsLayout = lazy(
  () => import('@/features/projects/settings/ProjectSettingsLayout'),
)
const ProjectGeneralSettings = lazy(
  () => import('@/features/projects/settings/ProjectGeneralSettings'),
)
const ProjectChatSettings = lazy(
  () => import('@/features/projects/settings/ProjectChatSettings'),
)
const ProjectReviewSettings = lazy(
  () => import('@/features/projects/settings/ProjectReviewSettings'),
)
const ProjectScheduledAnalysisSettings = lazy(
  () => import('@/features/projects/settings/ProjectScheduledAnalysisSettings'),
)
const ProjectTicketDistillSettings = lazy(
  () => import('@/features/projects/settings/ProjectTicketDistillSettings'),
)
const ProjectKnowledgeReviewSettings = lazy(
  () => import('@/features/projects/settings/ProjectKnowledgeReviewSettings'),
)
const ProjectDeploymentSettings = lazy(
  () => import('@/features/projects/settings/ProjectDeploymentSettings'),
)
const ProjectBackupSettings = lazy(
  () => import('@/features/projects/settings/ProjectBackupSettings'),
)
const ProjectDangerSettings = lazy(
  () => import('@/features/projects/settings/ProjectDangerSettings'),
)
const RepositoriesSettingsRoute = lazy(() =>
  import('@/features/projects/settings/section-routes').then((m) => ({
    default: m.RepositoriesSettingsRoute,
  })),
)
const FriendsSettingsRoute = lazy(() =>
  import('@/features/projects/settings/section-routes').then((m) => ({
    default: m.FriendsSettingsRoute,
  })),
)
const SmellExclusionsSettingsRoute = lazy(() =>
  import('@/features/projects/settings/section-routes').then((m) => ({
    default: m.SmellExclusionsSettingsRoute,
  })),
)
const QualitySettingsRoute = lazy(() =>
  import('@/features/projects/settings/section-routes').then((m) => ({
    default: m.QualitySettingsRoute,
  })),
)
const ChatPage = lazy(() => import('@/features/chat/components/ChatPage'))
const CodeBrowserPage = lazy(() => import('@/features/code-browser/components/CodeBrowserPage'))
const BranchesPage = lazy(() => import('@/features/branches'))
const CompliancePage = lazy(() => import('@/features/compliance'))
const QualityPage = lazy(() => import('@/features/quality/components/QualityPage'))
const ReviewPage = lazy(() =>
  import('@/features/review/components/ReviewPage').then((m) => ({
    default: m.ReviewPage,
  })),
)
const ExplorerPage = lazy(() => import('@/features/explorer/components/ExplorerPage'))
const KnowledgePage = lazy(() =>
  import('@/features/knowledge/components/KnowledgePage').then((m) => ({
    default: () => {
      const C = m.KnowledgePage
      return <C />
    },
  })),
)
const KnowledgeReviewPage = lazy(() =>
  import('@/features/knowledge-review/components/KnowledgeReviewPage').then((m) => ({
    default: () => {
      const C = m.KnowledgeReviewPage
      return <C />
    },
  })),
)
const TicketsPage = lazy(() =>
  import('@/features/tickets/components/TicketsPage').then((m) => ({
    default: () => {
      const C = m.TicketsPage
      return <C />
    },
  })),
)
const DefectsPage = lazy(() =>
  import('@/features/defects/components/DefectsPage').then((m) => ({ default: m.DefectsPage })),
)
const ConventionsPage = lazy(() => import('@/features/conventions'))
const McpLivePage = lazy(() =>
  import('@/features/telemetry/components/McpLivePage').then((m) => ({
    default: () => {
      const C = m.McpLivePage
      return <C />
    },
  })),
)
const ProfilePage = lazy(() => import('@/features/profile/components/ProfilePage'))
const ForgesSettingsPage = lazy(
  () => import('@/features/settings/forges/components/ForgesSettingsPage'),
)
const VMsSettingsPage = lazy(
  () => import('@/features/settings/vms/components/VMsSettingsPage'),
)
const BackendsSettingsPage = lazy(
  () => import('@/features/settings/backends/components/BackendsSettingsPage'),
)
const EditionsPage = lazy(() => import('@/features/editions/EditionsPage'))
const TicketSourcesSettingsPage = lazy(
  () => import('@/features/tickets/components/TicketSourcesSettingsPage'),
)
const AccessPage = lazy(() => import('@/features/admin/access/components/AccessPage'))
const UserProfilePage = lazy(
  () => import('@/features/admin/access/components/UserProfilePage'),
)
const RolePermissionsPage = lazy(
  () => import('@/features/admin/roles/components/RolePermissionsPage'),
)
const BranchSweepsPage = lazy(
  () => import('@/features/admin/branch-sweeps/components/BranchSweepsPage'),
)
const SystemHealthPage = lazy(
  () => import('@/features/admin/system-health/components/SystemHealthPage'),
)
const NewTaskPage = lazy(
  () => import('@/features/workspace/components/NewTaskPage'),
)
const TaskDetailPage = lazy(
  () => import('@/features/workspace/components/TaskDetailPage'),
)
const WorkspaceHubPage = lazy(
  () => import('@/features/workspace/components/WorkspaceHubPage'),
)
const WorkspaceLayout = lazy(
  () => import('@/features/workspace/components/WorkspaceLayout'),
)

// The open routes under the dashboard shell, in the order the router matches them.
const OPEN_SHELL_ROUTES: RouteObject[] = [
  {
    path: '/',
    element: (
      <SuspenseWrapper>
        <DashboardPage />
      </SuspenseWrapper>
    ),
  },
  {
    path: '/projects/:id',
    element: (
      <SuspenseWrapper>
        <ProjectDetailPage />
      </SuspenseWrapper>
    ),
  },
  {
    path: '/projects/:id/analysis/:jobId',
    element: (
      <SuspenseWrapper>
        <AnalysisProgressPage />
      </SuspenseWrapper>
    ),
  },
  {
    // `chat:view` opens the chat, as the gateway and the bridge demand it
    // (ADR-120); writing in it is `chat:edit`, decided on the page.
    path: '/projects/:id/chat',
    element: (
      <RequireProjectFeature feature="chat">
        <SuspenseWrapper>
          <ChatPage />
        </SuspenseWrapper>
      </RequireProjectFeature>
    ),
  },
  {
    // Deep-link into a specific conversation (migration 025). Same page;
    // the sidebar highlights the active conversation and the transcript
    // hydrates from the backend.
    path: '/projects/:id/chat/:conversationId',
    element: (
      <RequireProjectFeature feature="chat">
        <SuspenseWrapper>
          <ChatPage />
        </SuspenseWrapper>
      </RequireProjectFeature>
    ),
  },
  {
    path: '/projects/:id/code',
    element: (
      <SuspenseWrapper>
        <CodeBrowserPage />
      </SuspenseWrapper>
    ),
  },
  {
    // The whole project, or — with `?start_fqn=…` — the graph around one
    // entity. One page answers both; see the note in ExplorerPage.
    path: '/projects/:id/graph',
    element: (
      <SuspenseWrapper>
        <ExplorerPage />
      </SuspenseWrapper>
    ),
  },
  {
    // ADR-061 B1.6: the branch graph is graph data, served by graph-service
    // and gated with the rest of the graph router (`graph:view`).
    path: '/projects/:id/branches',
    element: (
      <SuspenseWrapper>
        <BranchesPage />
      </SuspenseWrapper>
    ),
  },
  {
    path: '/projects/:id/compliance',
    element: (
      <SuspenseWrapper>
        <CompliancePage />
      </SuspenseWrapper>
    ),
  },
  {
    path: '/projects/:id/quality',
    element: (
      <SuspenseWrapper>
        <QualityPage />
      </SuspenseWrapper>
    ),
  },
  {
    path: '/projects/:id/review',
    element: (
      <SuspenseWrapper>
        <ReviewPage />
      </SuspenseWrapper>
    ),
  },
  {
    path: '/projects/:id/conventions/:conventionSlug?',
    element: (
      <SuspenseWrapper>
        <ConventionsPage />
      </SuspenseWrapper>
    ),
  },
  {
    // ONE route, not two: `/knowledge` and `/knowledge/<type>/<id>` must keep the same page
    // mounted. A second route config would remount it on every open and reload the whole
    // listing — the 3.5 s redraw ADR-203 removed. The optional pair is the entry's address.
    path: '/projects/:id/knowledge/:entryType?/:entryId?',
    element: (
      <SuspenseWrapper>
        <KnowledgePage />
      </SuspenseWrapper>
    ),
  },
  {
    path: '/projects/:id/knowledge-review',
    element: (
      <RequireProjectFeature feature="knowledge">
        <SuspenseWrapper>
          <KnowledgeReviewPage />
        </SuspenseWrapper>
      </RequireProjectFeature>
    ),
  },
  {
    // ONE route: the list and the open defect keep the same page mounted (DF-8.2, as tickets).
    path: '/projects/:id/defects/:defectId?',
    element: (
      <RequireProjectFeature feature="knowledge">
        <SuspenseWrapper>
          <DefectsPage />
        </SuspenseWrapper>
      </RequireProjectFeature>
    ),
  },
  {
    // ONE route, not two: the list and the open ticket must keep the same page mounted
    // (ADR-203), or every open would remount the list and reload it.
    path: '/projects/:id/tickets/:ticketId?',
    element: (
      <SuspenseWrapper>
        <TicketsPage />
      </SuspenseWrapper>
    ),
  },
  {
    path: '/telemetry',
    element: (
      <SuspenseWrapper>
        <McpLivePage />
      </SuspenseWrapper>
    ),
  },
  {
    path: '/profile',
    element: (
      <SuspenseWrapper>
        <ProfilePage />
      </SuspenseWrapper>
    ),
  },
  {
    path: '/settings/forges',
    element: (
      <SuspenseWrapper>
        <ForgesSettingsPage />
      </SuspenseWrapper>
    ),
  },
  {
    path: '/settings/vms',
    element: (
      <SuspenseWrapper>
        <VMsSettingsPage />
      </SuspenseWrapper>
    ),
  },
  {
    // Static instructions — the grant is all that hides them (ADR-120).
    path: '/settings/backends',
    element: (
      <RequirePermission resourceType="settings" feature="backends" action="view">
        <SuspenseWrapper>
          <BackendsSettingsPage />
        </SuspenseWrapper>
      </RequirePermission>
    ),
  },
  {
    path: '/settings/ticket-sources',
    element: (
      <SuspenseWrapper>
        <TicketSourcesSettingsPage />
      </SuspenseWrapper>
    ),
  },
  {
    // Static text about the editions; every signed-in person may read it (OC-D27).
    path: '/settings/editions',
    element: (
      <SuspenseWrapper>
        <EditionsPage />
      </SuspenseWrapper>
    ),
  },
  {
    // Unified Users & Access hub (companies → users → roles, all inline).
    path: '/admin/access',
    element: (
      <RequirePermission resourceType="settings" feature="user_management" action="view">
        <SuspenseWrapper>
          <AccessPage />
        </SuspenseWrapper>
      </RequirePermission>
    ),
  },
  {
    // Single-user profile, opened from a user row on the Access screen
    // (carries ?company_id=). Admin actions: reset password, suspend.
    path: '/admin/access/users/:userId',
    element: (
      <RequirePermission resourceType="settings" feature="user_management" action="view">
        <SuspenseWrapper>
          <UserProfilePage />
        </SuspenseWrapper>
      </RequirePermission>
    ),
  },
  // Retired surfaces fold into /admin/access.
  { path: '/admin/users', element: <Navigate to="/admin/access" replace /> },
  { path: '/admin/companies', element: <Navigate to="/admin/access" replace /> },
  { path: '/admin/members', element: <Navigate to="/admin/access" replace /> },
  { path: '/admin/roles', element: <Navigate to="/admin/access" replace /> },
  {
    // Dense permission matrix for one role, opened from the Access screen's
    // Roles dialog (carries ?company_id=).
    path: '/admin/roles/:roleId',
    element: (
      <RequirePermission resourceType="settings" feature="user_management" action="view">
        <SuspenseWrapper>
          <RolePermissionsPage />
        </SuspenseWrapper>
      </RequirePermission>
    ),
  },
  {
    path: '/admin/branch-sweeps',
    element: (
      <RequirePermission requireAdmin>
        <SuspenseWrapper>
          <BranchSweepsPage />
        </SuspenseWrapper>
      </RequirePermission>
    ),
  },
  {
    path: '/admin/system-health',
    element: (
      <RequirePermission requireAdmin>
        <SuspenseWrapper>
          <SystemHealthPage />
        </SuspenseWrapper>
      </RequirePermission>
    ),
  },
  {
    // T5.2: nested layout — sidebar + main Outlet + right panel
    // persist across every /workspace/* child route.
    path: '/workspace',
    element: (
      <SuspenseWrapper>
        <WorkspaceLayout />
      </SuspenseWrapper>
    ),
    children: [
      {
        index: true,
        element: (
          <SuspenseWrapper>
            <WorkspaceHubPage />
          </SuspenseWrapper>
        ),
      },
      {
        path: 'new-task',
        element: (
          <SuspenseWrapper>
            <NewTaskPage />
          </SuspenseWrapper>
        ),
      },
      {
        path: 'tasks/:id',
        element: (
          <SuspenseWrapper>
            <TaskDetailPage />
          </SuspenseWrapper>
        ),
      },
    ],
  },
]

const OPEN_PROJECT_SETTINGS_SECTIONS: RouteObject[] = [
  { index: true, element: <Navigate to="general" replace /> },
  {
    path: 'general',
    element: (
      <SuspenseWrapper>
        <ProjectGeneralSettings />
      </SuspenseWrapper>
    ),
  },
  {
    path: 'repositories',
    element: (
      <SuspenseWrapper>
        <RepositoriesSettingsRoute />
      </SuspenseWrapper>
    ),
  },
  {
    path: 'friends',
    element: (
      <SuspenseWrapper>
        <FriendsSettingsRoute />
      </SuspenseWrapper>
    ),
  },
  {
    path: 'smell-exclusions',
    element: (
      <SuspenseWrapper>
        <SmellExclusionsSettingsRoute />
      </SuspenseWrapper>
    ),
  },
  {
    path: 'quality',
    element: (
      <SuspenseWrapper>
        <QualitySettingsRoute />
      </SuspenseWrapper>
    ),
  },
  {
    path: 'ai-chat',
    element: (
      <SuspenseWrapper>
        <ProjectChatSettings />
      </SuspenseWrapper>
    ),
  },
  {
    path: 'code-review',
    element: (
      <SuspenseWrapper>
        <ProjectReviewSettings />
      </SuspenseWrapper>
    ),
  },
  {
    path: 'knowledge-review',
    element: (
      <SuspenseWrapper>
        <ProjectKnowledgeReviewSettings />
      </SuspenseWrapper>
    ),
  },
  {
    path: 'scheduled-analysis',
    element: (
      <SuspenseWrapper>
        <ProjectScheduledAnalysisSettings />
      </SuspenseWrapper>
    ),
  },
  {
    path: 'ticket-distill',
    element: (
      <SuspenseWrapper>
        <ProjectTicketDistillSettings />
      </SuspenseWrapper>
    ),
  },
  {
    path: 'deployment',
    element: (
      <SuspenseWrapper>
        <ProjectDeploymentSettings />
      </SuspenseWrapper>
    ),
  },
  {
    path: 'backup',
    element: (
      <SuspenseWrapper>
        <ProjectBackupSettings />
      </SuspenseWrapper>
    ),
  },
  {
    path: 'danger',
    element: (
      <SuspenseWrapper>
        <ProjectDangerSettings />
      </SuspenseWrapper>
    ),
  },
]

/**
 * Everything that configures a project lives here, one URL per section, so a section can be
 * linked to and reloaded. The project detail page stays a read-only overview. The sections an
 * extension adds sit after the open ones.
 */
function projectSettingsRoute(added: ProjectSettingsSection[]): RouteObject {
  return {
    path: '/projects/:id/settings',
    element: (
      <RequireProjectFeature feature="settings">
        <SuspenseWrapper>
          <ProjectSettingsLayout />
        </SuspenseWrapper>
      </RequireProjectFeature>
    ),
    children: [
      ...OPEN_PROJECT_SETTINGS_SECTIONS,
      ...added.map((section) => ({ path: section.id, element: section.element })),
    ],
  }
}

const NO_SECTIONS: ProjectSettingsSection[] = []

const NOT_FOUND_ROUTE: RouteObject = {
  // Catch-all. Without it an unmatched URL raises a router 404 that lands
  // in `errorElement` and drops the shell; here the user keeps their
  // navigation and can just click away. Must stay LAST — it matches
  // everything.
  path: '*',
  element: <NotFoundPage />,
}

/**
 * The route table of the app: the open routes, then what `extension` adds under the shell.
 * `startUi` builds the router from it once.
 */
export function appRoutes(extension: UiExtension): RouteObject[] {
  return [
    {
      element: <DashboardLayout />,
      // Replaces the whole shell, so it renders standalone. Catches thrown loaders,
      // render errors, and lazy-chunk imports that 404 after a redeploy.
      errorElement: <RouteErrorPage />,
      // What the extension adds sits after the open routes and before the catch-all.
      children: [
        ...OPEN_SHELL_ROUTES,
        projectSettingsRoute(extension.projectSettingsSections ?? NO_SECTIONS),
        ...(extension.routes ?? []),
        NOT_FOUND_ROUTE,
      ],
    },
  ]
}
