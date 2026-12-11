/**
 * What AI Council Enterprise adds to this build, and where to ask for it (OC-D27, OC-D28, OC-D29).
 *
 * The one place in the open UI that names a paid feature: the hint and the Editions page read it,
 * and the open-tree gates allow those names in this file alone. It is text and an address; nothing
 * here switches anything on — the paid build is a separate installation.
 */

/** The site's pricing page: where "Learn more" and the trial request lead. */
export const EDITIONS_URL = 'https://aicouncil.io/pricing'

/** How long the trial key the site hands out runs. */
export const TRIAL_DAYS = 14

/** Where a person meets the feature in the product: the Editions page groups by it. */
export type FeatureArea = 'integrations' | 'organisation' | 'operations' | 'planning'

/**
 * The places that say which features they would offer in Enterprise. A screen of a place renders
 * `EnterpriseHint` with that place: one line naming every feature of it.
 */
export const HINT_PLACES = [
  'forges',
  'ticket-sources',
  'companies',
  'roles',
  'project-sources',
  'project-backup',
  'programs',
] as const

export type HintPlace = (typeof HINT_PLACES)[number]

export interface EnterpriseFeature {
  id: EnterpriseFeatureId
  name: string
  /** One sentence: what it lets a person do. */
  summary: string
  area: FeatureArea
  /** The screen that says this feature is missing from the open build. */
  place: HintPlace
}

export type EnterpriseFeatureId =
  | 'gitlab'
  | 'bitbucket'
  | 'jira'
  | 'redmine'
  | 'external-analyzers'
  | 'several-companies'
  | 'custom-roles'
  | 'document-sources'
  | 'backups'
  | 'programs'

export const ENTERPRISE_FEATURES: readonly EnterpriseFeature[] = [
  {
    id: 'gitlab',
    name: 'GitLab',
    summary: 'Analyse projects from GitLab, including self-hosted GitLab, and push task branches to it.',
    area: 'integrations',
    place: 'forges',
  },
  {
    id: 'bitbucket',
    name: 'Bitbucket',
    summary: 'Analyse projects from Bitbucket Cloud and Bitbucket Data Center.',
    area: 'integrations',
    place: 'forges',
  },
  {
    id: 'jira',
    name: 'Jira',
    summary: "Read a project's Jira issues and turn them into knowledge.",
    area: 'integrations',
    place: 'ticket-sources',
  },
  {
    id: 'redmine',
    name: 'Redmine',
    summary: "Read a project's Redmine issues and turn them into knowledge.",
    area: 'integrations',
    place: 'ticket-sources',
  },
  {
    id: 'external-analyzers',
    name: 'SonarQube',
    summary: "Bring SonarQube's findings into a project's quality view.",
    area: 'integrations',
    place: 'project-sources',
  },
  {
    id: 'several-companies',
    name: 'Several companies',
    summary: 'Run several companies on one installation, each with its own people, projects and access.',
    area: 'organisation',
    place: 'companies',
  },
  {
    id: 'custom-roles',
    name: 'Custom roles',
    summary: 'Define roles of your own and change what each role may do, beyond the three built-in ones.',
    area: 'organisation',
    place: 'roles',
  },
  {
    id: 'document-sources',
    name: 'Document sources',
    summary: 'Turn the documents in a Google Drive folder into project knowledge, and re-read them when they change.',
    area: 'operations',
    place: 'project-sources',
  },
  {
    id: 'backups',
    name: 'Backups',
    summary: 'Back the graph up every night and prove each week that the backup restores.',
    area: 'operations',
    place: 'project-backup',
  },
  {
    id: 'programs',
    name: 'Programs',
    summary:
      'See where every program of a project stands: what is in progress, what waits for a decision, and what is stuck.',
    area: 'planning',
    place: 'programs',
  },
]

/** The features a place names, in the catalog's order. */
export function featuresAt(place: HintPlace): EnterpriseFeature[] {
  return ENTERPRISE_FEATURES.filter((feature) => feature.place === place)
}

/** Names as a sentence reads them: "A", "A and B", "A, B and C". */
export function featureNames(names: readonly string[]): string {
  if (names.length < 2) return names.join('')
  return `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`
}
