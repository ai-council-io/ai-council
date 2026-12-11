/**
 * The ticket systems Council reads — a mirror of `ai_council_shared.ticket_providers`
 * (ADR-173): Redmine, GitHub issues, Jira.
 *
 * The server's list is the source; this copy exists only because the browser cannot import
 * it. `tests/unit/test_shared/test_ticket_providers_are_one_list.py` compares the two — the
 * keys and each default API address — so a tracker added on one side alone fails the build
 * instead of shipping a form the server refuses, or a tracker nobody can pick.
 *
 * What the server does not need and this list carries: the words and the text format each
 * tracker is shown with.
 */

export type TicketProviderKey = 'redmine' | 'github' | 'jira'

export interface TicketProviderSpec {
  key: TicketProviderKey
  displayName: string
  /** Where the tracker's API answers when the person does not say; '' when there is no
   *  such place (every Redmine is someone's own server). */
  defaultBaseUrl: string
  /** How ticket text reaches the browser: Redmine's HTML text format, or markdown (GitHub's own,
   *  and Jira's wiki markup converted by ticketing-service). */
  textFormat: 'redmine-html' | 'markdown'
  /** Whether the tracker keeps a percent done (Redmine's `done_ratio`). The others send none, and
   *  a 0 drawn for them would be a measurement nobody made. */
  reportsProgress: boolean
  /** What one ticket source is on this tracker. */
  projectNoun: string
  /** Where this tracker's ticket ids are unique — a Council project reads tickets from one
   *  of these (`ai_council_shared.ticket_providers.IdScope`). */
  idSpaceNoun: string
  addressLabel: string
  addressPlaceholder: string
  addressHint: string
  /** Who the secret signs in as, for a tracker that asks for it beside the secret (Jira Cloud's
   *  Atlassian account email). Absent: the secret signs in alone. */
  account?: { label: string; placeholder: string; hint: string }
  /** The credential's name exactly as the tracker's own pages print it. */
  keyLabel: string
  /** The short word for it in buttons, badges and sentences — the tail of `keyLabel`
   *  ("token" of "Personal access token"), never a word the tracker does not use. A
   *  GitHub section that said "key" beside a GitHub App page offering "Client secrets"
   *  got the client secret saved as the token (2026-09-28). */
  keyNoun: string
  keyHint: string
  /** The page where the credential is made, when the tracker has one public place for it. */
  keyPage?: { url: string; label: string }
  linkPlaceholder: string
  linkHint: string
  /** A project link on the person's own tracker, from the address their credential holds — the
   *  kind of link they would paste, on a host they recognise. */
  exampleLink: (address: string) => string
}

export const TICKET_PROVIDERS: readonly TicketProviderSpec[] = [
  {
    key: 'redmine',
    displayName: 'Redmine',
    defaultBaseUrl: '',
    textFormat: 'redmine-html',
    reportsProgress: true,
    projectNoun: 'project',
    idSpaceNoun: 'Redmine server',
    addressLabel: 'Redmine URL',
    addressPlaceholder: 'https://redmine.example.com',
    addressHint: 'The address you open Redmine at.',
    keyLabel: 'API access key',
    keyNoun: 'key',
    keyHint: 'In Redmine: My account → API access key.',
    linkPlaceholder: 'https://redmine.example.com/projects/my-project',
    linkHint:
      'Open the project in Redmine and copy the address from the browser. Any page inside the project works: its overview, issue list or wiki.',
    exampleLink: (address) => `${address}/projects/my-project`,
  },
  {
    key: 'github',
    displayName: 'GitHub',
    defaultBaseUrl: 'https://api.github.com',
    textFormat: 'markdown',
    reportsProgress: false,
    projectNoun: 'repository',
    idSpaceNoun: 'GitHub repository',
    addressLabel: 'API address',
    addressPlaceholder: 'https://api.github.com',
    addressHint: 'Keep it for github.com. For GitHub Enterprise: https://<your-host>/api/v3.',
    keyLabel: 'Personal access token',
    keyNoun: 'token',
    keyHint:
      'On GitHub: Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token. Repository access “Public repositories”, the default, is enough for a public repository’s issues. The token starts with github_pat_ (ghp_ for a classic one). A GitHub App’s client secret is a different credential and GitHub refuses it here.',
    keyPage: {
      url: 'https://github.com/settings/personal-access-tokens/new',
      label: 'Generate a token on github.com',
    },
    linkPlaceholder: 'https://github.com/owner/repository',
    linkHint:
      'Paste the repository’s address, or owner/repository. Only its issues are read — pull requests are not tickets.',
    // An API address → the host people see: api.github.com → github.com, and a GitHub
    // Enterprise https://host/api/v3 → https://host.
    exampleLink: (address) =>
      `${address.replace(/\/api\/v3$/, '').replace('://api.github.com', '://github.com')}/owner/repository`,
  },
  {
    key: 'jira',
    displayName: 'Jira',
    defaultBaseUrl: '',
    textFormat: 'markdown',
    reportsProgress: false,
    projectNoun: 'project',
    idSpaceNoun: 'Jira site',
    addressLabel: 'Jira URL',
    addressPlaceholder: 'https://your-site.atlassian.net',
    addressHint:
      'The address you open Jira at: https://<site>.atlassian.net for Jira Cloud, your own server for Jira Data Center or Server.',
    account: {
      label: 'Email',
      placeholder: 'you@example.com',
      hint: 'Jira Cloud only: the email of the Atlassian account the API token belongs to. Leave it empty for Jira Data Center or Server — a personal access token signs in alone.',
    },
    keyLabel: 'API token or personal access token',
    keyNoun: 'token',
    keyHint:
      'Jira Cloud: Atlassian account settings → Security → Create and manage API tokens → Create API token (the one without scopes). Jira Data Center or Server: your avatar → Profile → Personal Access Tokens → Create token.',
    keyPage: {
      url: 'https://id.atlassian.com/manage-profile/security/api-tokens',
      label: 'Create an API token for Jira Cloud',
    },
    linkPlaceholder: 'https://your-site.atlassian.net/browse/PROJ',
    linkHint:
      'Open any page of the project in Jira — its board, its issue list or one issue — and copy the address from the browser. Or type the project key, e.g. PROJ.',
    exampleLink: (address) => `${address}/browse/PROJ`,
  },
]

export function ticketProvider(key: string): TicketProviderSpec | undefined {
  return TICKET_PROVIDERS.find((spec) => spec.key === key)
}

/** The tracker's name for a provider key, or the key itself for one this build does not know. */
export function trackerName(key: string): string {
  return ticketProvider(key)?.displayName ?? key
}

/** "a, b or c", in the order given. */
function anyOf(items: string[]): string {
  return items.length < 2 ? items.join('') : `${items.slice(0, -1).join(', ')} or ${items[items.length - 1]}`
}

/** What can be bound as a ticket source among `specs` — the trackers this installation reads
 *  (`useNamedTrackers`): "a Redmine project, a GitHub repository or a Jira project"; "a ticket
 *  source" while none is known. */
export function bindableSources(specs: readonly TicketProviderSpec[]): string {
  if (specs.length === 0) return 'a ticket source'
  return anyOf(specs.map((spec) => `a ${spec.displayName} ${spec.projectNoun}`))
}

/** Where one Council project reads its tickets from among `specs`: "one Redmine server, one
 *  GitHub repository or one Jira site"; '' while none is known. */
export function oneIdSpace(specs: readonly TicketProviderSpec[]): string {
  return anyOf(specs.map((spec) => `one ${spec.idSpaceNoun}`))
}
