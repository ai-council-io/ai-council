import {
  Archive,
  BookCheck,
  CalendarClock,
  Filter,
  GitFork,
  Info,
  MessagesSquare,
  Rocket,
  ScanSearch,
  ShieldAlert,
  ShieldCheck,
  Ticket,
  Users,
  type LucideIcon,
} from 'lucide-react'
import type { ProjectSettingsSection, UiExtension } from '@/app/extension'

/**
 * Registry of the project-settings sections. Single source of truth for the
 * left sub-nav, the section headings, and the route table — adding a section
 * means adding one row here plus its route element.
 *
 * The three groups are not decoration: they say what kind of thing the user is
 * about to touch. `project` is identity (read-only facts), `sources` is what
 * feeds the knowledge base and the analysis, `operations` is what runs against
 * the project or destroys it.
 */
export type SettingsSectionId =
  | 'general'
  | 'repositories'
  | 'friends'
  | 'smell-exclusions'
  | 'quality'
  | 'scheduled-analysis'
  | 'ai-chat'
  | 'code-review'
  | 'knowledge-review'
  | 'ticket-distill'
  | 'deployment'
  | 'backup'
  | 'danger'

export type SettingsGroupId = 'project' | 'sources' | 'operations'

export interface SettingsSection {
  id: SettingsSectionId
  label: string
  /** One line under the section heading: what this section governs. */
  description: string
  icon: LucideIcon
  group: SettingsGroupId
}

export const SETTINGS_GROUPS: { id: SettingsGroupId; label: string }[] = [
  { id: 'project', label: 'Project' },
  { id: 'sources', label: 'Sources' },
  { id: 'operations', label: 'Operations' },
]

export const SETTINGS_SECTIONS: SettingsSection[] = [
  {
    id: 'general',
    label: 'General',
    description: 'Identity and origin of this project.',
    icon: Info,
    group: 'project',
  },
  {
    id: 'repositories',
    label: 'Repositories',
    description: 'The git repositories this project is built from.',
    icon: GitFork,
    group: 'sources',
  },
  {
    id: 'friends',
    label: 'Friendly projects',
    description:
      'Projects this one may read — their code and their knowledge base.',
    icon: Users,
    group: 'sources',
  },
  {
    id: 'smell-exclusions',
    label: 'Smell exclusions',
    description: 'Paths whose findings are analysed but not recorded.',
    icon: Filter,
    group: 'sources',
  },
  {
    id: 'quality',
    label: 'Quality commands',
    description: 'Default lint and test commands tasks inherit before a commit.',
    icon: ShieldCheck,
    group: 'operations',
  },
  {
    id: 'scheduled-analysis',
    label: 'Scheduled analysis',
    description:
      'Whether this project is analysed every night and on each push to its default branch, '
      + 'and its branches swept every hour.',
    icon: CalendarClock,
    group: 'operations',
  },
  {
    id: 'ai-chat',
    label: 'AI chat',
    description:
      'The model that answers this project’s AI chat, chosen from the models this '
      + 'installation’s Claude Code configuration names.',
    icon: MessagesSquare,
    group: 'operations',
  },
  {
    id: 'code-review',
    label: 'Code review',
    description:
      'The model that reviews this project’s changes, and the language its findings '
      + 'are written in.',
    icon: ScanSearch,
    group: 'operations',
  },
  {
    id: 'knowledge-review',
    label: 'Knowledge review',
    description:
      'Whether this project’s knowledge entries are checked against its code, by which model, '
      + 'and how many a day.',
    icon: BookCheck,
    group: 'operations',
  },
  {
    id: 'ticket-distill',
    label: 'Ticket distillation',
    description:
      'Whether this project’s tickets are turned into knowledge entries, by which model, and how '
      + 'many a day.',
    icon: Ticket,
    group: 'operations',
  },
  {
    id: 'deployment',
    label: 'Deployment',
    description:
      'How this project is started, and the files and variables it needs to '
      + 'run that its repository does not carry.',
    icon: Rocket,
    group: 'operations',
  },
  {
    id: 'backup',
    label: 'Backup',
    description:
      'Move this project’s knowledge base between AI Council instances.',
    icon: Archive,
    group: 'operations',
  },
  {
    id: 'danger',
    label: 'Danger zone',
    description: 'Clear the indexed data, or delete the project for good.',
    icon: ShieldAlert,
    group: 'operations',
  },
]

/** Look up an open section by its URL segment. */
export function findSection(id: string | undefined): SettingsSection | undefined {
  return SETTINGS_SECTIONS.find((s) => s.id === id)
}

/** A row of the settings nav: an open section, or one an extension adds. */
export type SettingsNavSection = SettingsSection | Omit<ProjectSettingsSection, 'element'>

const NO_EXTENSION_SECTIONS: ProjectSettingsSection[] = []

/**
 * The settings sections of a build: the open ones, then the ones `extension` adds. The nav (which
 * draws them group by group, so an added section follows the open ones of its group) and the
 * breadcrumb trail read this; the route table reads the same field of the extension.
 */
export function settingsSections(extension: UiExtension): SettingsNavSection[] {
  return [...SETTINGS_SECTIONS, ...(extension.projectSettingsSections ?? NO_EXTENSION_SECTIONS)]
}
