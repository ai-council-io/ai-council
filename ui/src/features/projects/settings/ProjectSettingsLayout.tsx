import type { FocusEvent } from 'react'
import { NavLink, Outlet, useLocation, useParams, Link } from 'react-router'
import { ArrowLeft } from 'lucide-react'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { GrantName, PermissionNote } from '@/components/common/PermissionNote'
import { grantLabel } from '@/features/admin/roles/catalog'
import { cn } from '@/lib/utils'
import { useProject } from '../api/use-project'
import { useCanManageProject } from '../lib/use-can-manage-project'
import { useUiExtension } from '@/app/extension'
import { SETTINGS_GROUPS, settingsSections, type SettingsNavSection } from './sections'
import { ProjectUnavailable } from '../components/ProjectUnavailable'

function revealFocusedSection({ currentTarget: nav, target }: FocusEvent<HTMLElement>) {
  if (!(target instanceof HTMLAnchorElement) || !target.matches(':focus-visible')) return
  if (nav.scrollWidth <= nav.clientWidth) return

  const link = target.getBoundingClientRect()
  const style = getComputedStyle(target)
  const outlineOutset = parseFloat(style.outlineWidth) + parseFloat(style.outlineOffset)
  const left = nav.getBoundingClientRect().left + nav.clientLeft
  const right = left + nav.clientWidth
  const leftClipping = link.left - outlineOutset - left
  const rightClipping = link.right + outlineOutset - right

  if (leftClipping < 0) {
    nav.scrollLeft += Math.floor(leftClipping)
  } else if (rightClipping > 0) {
    nav.scrollLeft += Math.ceil(rightClipping)
  }
}

function SectionLink({ section, active }: { section: SettingsNavSection; active: boolean }) {
  return (
    <NavLink
      to={section.id}
      title={section.description}
      className={cn(
        'flex items-center gap-2.5 whitespace-nowrap rounded-md px-3 py-2 text-sm transition-colors',
        'border-l-2 md:w-full',
        'focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring',
        active
          ? 'border-primary bg-accent font-medium text-accent-foreground'
          : 'border-transparent text-muted-foreground hover:bg-accent/50 hover:text-foreground',
      )}
    >
      <section.icon className="h-4 w-4 shrink-0" />
      {section.label}
    </NavLink>
  )
}

/**
 * The section nav: the open sections and the ones the extension adds, each in its group.
 * Horizontal strip on phones, rail on md+.
 */
function SettingsSectionNav({ activeId }: { activeId: string }) {
  const sections = settingsSections(useUiExtension())
  return (
    <nav
      aria-label="Settings sections"
      onFocus={revealFocusedSection}
      className={cn(
        'flex shrink-0 gap-1 overflow-x-auto p-1.5',
        'md:w-52 md:flex-col md:overflow-visible md:p-0',
      )}
    >
      {SETTINGS_GROUPS.map((group) => {
        const items = sections.filter((s) => s.group === group.id)
        if (items.length === 0) return null
        return (
          <div key={group.id} className="contents md:block md:space-y-0.5">
            <div className="hidden px-3 pt-3 pb-1 text-[10px] font-semibold uppercase tracking-[0.12em] text-muted-foreground/60 md:block">
              {group.label}
            </div>
            {items.map((section) => (
              <SectionLink key={section.id} section={section} active={activeId === section.id} />
            ))}
          </div>
        )
      })}
    </nav>
  )
}

/**
 * Project settings shell (`/projects/:id/settings/*`).
 *
 * Every section owns a URL, so a section can be linked to, reloaded, and
 * bookmarked — the reason this is a nested route table rather than tab state.
 * The project is fetched once here and handed to sections through the outlet
 * context; sections keep the cards they had on the old detail page.
 */
export default function ProjectSettingsLayout() {
  const { id } = useParams<{ id: string }>()
  const { data: project, isLoading, error } = useProject(id)
  const canManage = useCanManageProject(project)
  const location = useLocation()

  // /projects/:id/settings/<section>
  const activeId = location.pathname.split('/')[4] ?? ''

  if (isLoading) {
    return (
      <div className="flex justify-center py-12">
        <LoadingSpinner size={32} />
      </div>
    )
  }

  if (error || !project) {
    return <ProjectUnavailable error={error} lastSeen={project} />
  }

  return (
    <div className="space-y-6 p-6">
      <div className="space-y-1">
        <Link
          to={`/projects/${project.id}`}
          className="inline-flex items-center gap-1.5 text-sm text-muted-foreground transition-colors hover:text-foreground"
        >
          <ArrowLeft className="h-3.5 w-3.5" />
          {project.name}
        </Link>
        <h1 className="text-2xl font-bold tracking-tight">Project settings</h1>
      </div>

      <div className="flex flex-col gap-6 md:flex-row md:items-start">
        <SettingsSectionNav activeId={activeId} />

        {/* Capped: settings are forms and prose, and an input stretched across
            a 2000px monitor is unreadable. */}
        <div className="min-w-0 max-w-4xl flex-1 space-y-6">
          {/* Say up front why the controls are missing. Without this a viewer
              reads a settings screen with nothing to click and assumes the
              page is broken. */}
          {!canManage && (
            <PermissionNote testId="read-only-notice">
              You can see these settings. Changing them needs{' '}
              <GrantName>{grantLabel('project_feature', 'settings', 'edit')}</GrantName> on{' '}
              {project.name}.
            </PermissionNote>
          )}
          <Outlet context={{ project, canManage }} />
        </div>
      </div>
    </div>
  )
}
