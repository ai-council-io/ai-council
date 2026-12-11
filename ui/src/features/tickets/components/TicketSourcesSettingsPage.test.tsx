import { describe, expect, it, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'

let held: string[] = []
// What the gateway answers per tracker; a tracker absent here has nothing stored.
let stored: Record<
  string,
  { configured: boolean; has_key?: boolean; base_url?: string; account?: string }
> = {}
// What each tracker's form sent to the gateway.
const saved = vi.hoisted(() => ({ calls: [] as Array<{ provider: string; vars: unknown }> }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/features/auth/hooks/use-permissions', () => ({
  usePermissions: () => ({
    can: (rt: string, feature: string, action: string) => held.includes(`${rt}:${feature}:${action}`),
  }),
}))
// The trackers the server says this installation reads (ADR-230); every one unless a test says.
const named = vi.hoisted(() => ({ keys: ['redmine', 'github', 'jira'] as string[] }))
vi.mock('../api/use-ticket-providers', async (importActual) => {
  const actual = await importActual<typeof import('../api/use-ticket-providers')>()
  return {
    ...actual,
    useTicketProviders: () => ({ data: named.keys, isPending: false, isError: false }),
    useNamedTrackers: () => actual.namedTrackers(named.keys),
  }
})
vi.mock('../api/use-ticket-credentials', () => ({
  useTicketCredentials: (provider: string) => ({
    data: stored[provider] ?? { configured: false },
    isLoading: false,
  }),
  useSetTicketCredentials: (provider: string) => ({
    mutateAsync: async (vars: unknown) => {
      saved.calls.push({ provider, vars })
      return {}
    },
    isPending: false,
  }),
  useDeleteTicketCredentials: () => ({ mutate: vi.fn(), isPending: false }),
  useTestTicketConnection: () => ({ mutate: vi.fn(), isPending: false }),
}))

import TicketSourcesSettingsPage from './TicketSourcesSettingsPage'

// The gateway gates ticketing credentials on `settings:ticket_sources` (ticket_credentials.py);
// the page asked `document_sources`, so a member granted Ticket Sources was turned away and one
// granted Document Sources was shown a page whose every call answered 403.
const section = (name: string) => screen.getByRole('region', { name })

// Measured 2026-09-28: GitHub calls the credential a "personal access token"; the GitHub
// section's button, badge and note said "key". Beside a GitHub App page whose "Client secrets"
// section is the nearest thing to a key, the App's client secret was saved as the token and
// GitHub answered 401. Each tracker's section speaks that tracker's words.
describe('each tracker is described in its own words', () => {
  beforeEach(() => {
    held = ['settings:ticket_sources:view', 'settings:ticket_sources:edit']
    stored = {}
  })

  it('GitHub asks for a token and never says key', () => {
    render(<TicketSourcesSettingsPage />)
    const github = section('GitHub')
    expect(within(github).getByRole('button', { name: 'Save token' })).toBeInTheDocument()
    expect(within(github).getByText(/the token is stored encrypted/i)).toBeInTheDocument()
    expect(github.textContent).not.toMatch(/\bkey\b/i)
  })

  it('Redmine keeps its own word, key', () => {
    render(<TicketSourcesSettingsPage />)
    const redmine = section('Redmine')
    expect(within(redmine).getByRole('button', { name: 'Save key' })).toBeInTheDocument()
    expect(within(redmine).getByLabelText('API access key')).toBeInTheDocument()
    expect(redmine.textContent).not.toMatch(/\btoken\b/i)
  })

  it('a stored credential is badged by its own name', () => {
    stored = {
      github: { configured: true, has_key: true, base_url: 'https://api.github.com' },
      redmine: { configured: true, has_key: true, base_url: 'https://rm.example.com/' },
    }
    render(<TicketSourcesSettingsPage />)
    expect(within(section('GitHub')).getByText('Token set')).toBeInTheDocument()
    expect(within(section('Redmine')).getByText('Key set')).toBeInTheDocument()
    expect(section('GitHub').textContent).not.toMatch(/\bkey\b/i)
  })

  it('GitHub says where the token is made, what it looks like, and what it is not', () => {
    render(<TicketSourcesSettingsPage />)
    const github = section('GitHub')
    expect(within(github).getByRole('link', { name: /generate a token on github/i })).toHaveAttribute(
      'href',
      'https://github.com/settings/personal-access-tokens/new',
    )
    expect(github).toHaveTextContent('github_pat_')
    expect(github).toHaveTextContent(/client secret/i)
  })
})

describe('TicketSourcesSettingsPage', () => {
  beforeEach(() => {
    held = []
    stored = {}
  })

  it('opens for a holder of Ticket Sources · View', () => {
    held = ['settings:ticket_sources:view']
    render(<TicketSourcesSettingsPage />)
    expect(screen.queryByTestId('ticket-sources-denied')).toBeNull()
    expect(screen.getByLabelText('Redmine URL')).toBeInTheDocument()
  })

  it('shows a View holder the form with nothing to change, naming the grant that edits', () => {
    held = ['settings:ticket_sources:view']
    render(<TicketSourcesSettingsPage />)
    expect(screen.getByLabelText('Redmine URL')).toBeDisabled()
    expect(screen.getByRole('note')).toHaveTextContent('Ticket Sources · Edit')
  })

  it('says in one line which trackers come with AI Council Enterprise (OC-10.2)', () => {
    held = ['settings:ticket_sources:view']
    render(<TicketSourcesSettingsPage />)
    expect(screen.getByText(/Available in AI Council Enterprise: Jira and Redmine\./)).toBeInTheDocument()
  })

  it('offers GitHub beside Redmine, with the public API address already filled in', () => {
    held = ['settings:ticket_sources:view', 'settings:ticket_sources:edit']
    render(<TicketSourcesSettingsPage />)
    expect(screen.getByRole('heading', { name: 'GitHub' })).toBeInTheDocument()
    expect(screen.getByLabelText('API address')).toHaveValue('https://api.github.com')
    expect(screen.getByLabelText('Personal access token')).toBeEnabled()
    // Redmine has no public address to assume: its field starts empty.
    expect(screen.getByLabelText('Redmine URL')).toHaveValue('')
  })

  it('gives a View holder every tracker read-only', () => {
    held = ['settings:ticket_sources:view']
    render(<TicketSourcesSettingsPage />)
    expect(screen.getByLabelText('API address')).toBeDisabled()
    expect(screen.getByLabelText('Personal access token')).toBeDisabled()
  })

  it('turns away a holder of Document Sources alone, naming the grant it needs', () => {
    held = ['settings:document_sources:view', 'settings:document_sources:edit']
    render(<TicketSourcesSettingsPage />)
    expect(screen.getByTestId('ticket-sources-denied')).toHaveTextContent('Ticket Sources · View')
  })
})

// Jira Cloud signs in with the email of an Atlassian account beside its API token; Jira Data
// Center with a personal access token alone. One form serves both, so the email is optional and
// only Jira's form has it — a Redmine or GitHub form asking for an email would ask for nothing
// those trackers read.
describe('Jira asks for its email beside the token, and only Jira does', () => {
  beforeEach(() => {
    held = ['settings:ticket_sources:view', 'settings:ticket_sources:edit']
    stored = {}
    saved.calls = []
  })

  it('offers an Email field on Jira alone, saying when to leave it empty', () => {
    render(<TicketSourcesSettingsPage />)
    const jira = section('Jira')
    expect(within(jira).getByLabelText('Email')).toBeInTheDocument()
    expect(within(jira).getByLabelText('API token or personal access token')).toBeInTheDocument()
    expect(jira).toHaveTextContent(/leave it empty for jira data center/i)
    expect(within(section('Redmine')).queryByLabelText('Email')).toBeNull()
    expect(within(section('GitHub')).queryByLabelText('Email')).toBeNull()
    expect(jira.textContent).not.toMatch(/\bkey\b/i)
  })

  it('saves the email with the token', async () => {
    render(<TicketSourcesSettingsPage />)
    const jira = section('Jira')
    fireEvent.change(within(jira).getByLabelText('Jira URL'), {
      target: { value: 'https://acme.atlassian.net' },
    })
    fireEvent.change(within(jira).getByLabelText('Email'), { target: { value: ' dev@acme.example ' } })
    fireEvent.change(within(jira).getByLabelText('API token or personal access token'), {
      target: { value: 'ATATT-token' },
    })
    fireEvent.click(within(jira).getByRole('button', { name: 'Save token' }))
    await waitFor(() => expect(saved.calls).toHaveLength(1))
    expect(saved.calls[0]).toEqual({
      provider: 'jira',
      vars: { base_url: 'https://acme.atlassian.net', account: 'dev@acme.example', api_key: 'ATATT-token' },
    })
  })

  it('shows the email a stored credential signs in as', () => {
    stored = {
      jira: { configured: true, has_key: true, base_url: 'https://acme.atlassian.net', account: 'dev@acme.example' },
    }
    render(<TicketSourcesSettingsPage />)
    expect(section('Jira')).toHaveTextContent('as dev@acme.example')
    expect(within(section('Jira')).getByText('Token set')).toBeInTheDocument()
  })
})

// Measured 2026-10-22 in Chrome on an empty Jira form: the browser took the address/email field
// and the password-type field for a sign-in form and filled in the Council login — the Email got
// the operator's address, the token field the operator's PASSWORD. Autofill fires input events,
// so the draft held them, and one click on Save would have stored the Council password as a Jira
// token. `autocomplete="off"` does not stop Chrome on a password field; `new-password` does.
describe('the browser is not invited to fill a sign-in into a credential form', () => {
  beforeEach(() => {
    held = ['settings:ticket_sources:view', 'settings:ticket_sources:edit']
    stored = {}
  })

  it.each(['Redmine', 'GitHub', 'Jira'])('%s marks its secret as a new one and its other fields off', (name) => {
    render(<TicketSourcesSettingsPage />)
    const inputs = Array.from(section(name).querySelectorAll('input'))
    const secret = inputs.filter((i) => i.type === 'password')
    expect(secret).toHaveLength(1)
    expect(secret[0]).toHaveAttribute('autocomplete', 'new-password')
    for (const field of inputs.filter((i) => i.type !== 'password')) {
      expect(field).toHaveAttribute('autocomplete', 'off')
    }
  })
})

// An open build reads GitHub issues only (ADR-230): a section for Jira or Redmine there would ask
// for a credential the server can never use.
describe('only the trackers the server names have a section', () => {
  beforeEach(() => {
    held = ['settings:ticket_sources:view', 'settings:ticket_sources:edit']
    stored = {}
  })

  it('an open build shows GitHub alone', () => {
    named.keys = ['github']
    render(<TicketSourcesSettingsPage />)
    expect(section('GitHub')).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Jira' })).toBeNull()
    expect(screen.queryByRole('region', { name: 'Redmine' })).toBeNull()
  })

  it('a build that reads every tracker shows each of them', () => {
    named.keys = ['redmine', 'github', 'jira']
    render(<TicketSourcesSettingsPage />)
    for (const name of ['Redmine', 'GitHub', 'Jira']) expect(section(name)).toBeInTheDocument()
  })
})
