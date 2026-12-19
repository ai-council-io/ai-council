import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'

import type { DeploymentSecret } from './api/use-deployment'

/**
 * The deployment section shows WHAT is stored and WHERE it lands — never a
 * value. A licence key rendered back into a page is the leak this whole feature
 * exists to prevent, so the screen is written to have no way of doing it.
 */

const mockSecrets = vi.fn<() => { data?: { secrets: DeploymentSecret[] } }>()
const saveChecks = vi.fn()

vi.mock('./api/use-deployment', () => ({
  useDeploymentSecrets: () => mockSecrets(),
  useUpsertDeploymentSecret: () => ({ mutate: vi.fn(), isPending: false }),
  useDeleteDeploymentSecret: () => ({ mutate: vi.fn(), isPending: false }),
  useSaveDeploymentManifest: () => ({ mutate: vi.fn(), isPending: false }),
  useSaveCheckCommands: () => ({ mutate: saveChecks, isPending: false }),
  // The keys the server reads, taken from the module rather than spelled out here.
  CHECK_COMMANDS_KEY: 'check_commands',
  CHECK_COMMANDS_EVIDENCE_KEY: 'check_commands_evidence',
}))

const mockContext = vi.fn()
vi.mock('./use-settings-context', () => ({
  useProjectSettingsContext: () => mockContext(),
}))

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

import ProjectDeploymentSettings from './ProjectDeploymentSettings'

function setup(
  secrets: DeploymentSecret[],
  {
    canManage = true, manifest = '', evidence = '',
    checks = undefined as string[] | undefined, checksEvidence = '',
  } = {},
) {
  mockSecrets.mockReturnValue({ data: { secrets } })
  mockContext.mockReturnValue({
    project: {
      id: 'p-1',
      settings: {
        deployment_manifest: manifest,
        deployment_manifest_evidence: evidence,
        ...(checks === undefined ? {} : { check_commands: checks }),
        check_commands_evidence: checksEvidence,
      },
    },
    canManage,
  })
  return render(<ProjectDeploymentSettings />)
}

describe('ProjectDeploymentSettings', () => {
  it('shows a file and where it lands', () => {
    setup([{
      kind: 'file', name: '.env',
      target_path: 'infrastructure/.env',
      description: 'Council licence + DB creds',
    }])
    expect(screen.getByText('.env')).toBeInTheDocument()
    expect(screen.getByText('infrastructure/.env')).toBeInTheDocument()
    expect(screen.getByText('Council licence + DB creds')).toBeInTheDocument()
  })

  it('says a path is not established rather than showing it blank', () => {
    // An empty path is a real state — "nobody knows yet" — and the agent
    // resolves it. Rendering nothing would read as a bug.
    setup([{ kind: 'file', name: 'license.pem', target_path: '', description: '' }])
    expect(screen.getByText(/destination not established yet/i)).toBeInTheDocument()
  })

  it('lists variables without any value', () => {
    setup([{
      kind: 'variable', name: 'LICENSE_KEY', target_path: '',
      description: 'Council licence',
    }])
    expect(screen.getByText('LICENSE_KEY')).toBeInTheDocument()
    // The API never returns one; the screen must not invent an affordance for it.
    expect(screen.queryByText(/LIC-/)).toBeNull()
  })

  it('renders the stored manifest for editing', () => {
    setup([], { manifest: 'docker compose up -d' })
    expect(screen.getByDisplayValue('docker compose up -d')).toBeInTheDocument()
  })

  it('hides every mutation affordance from a read-only viewer', () => {
    setup(
      [{ kind: 'variable', name: 'LICENSE_KEY', target_path: '', description: '' }],
      { canManage: false },
    )
    expect(screen.queryByRole('button', { name: /remove LICENSE_KEY/i })).toBeNull()
    expect(screen.queryByRole('button', { name: /^add$/i })).toBeNull()
  })

  it('shows how the recipe was established', () => {
    // A recipe an agent read off a compose file and one it actually ran look
    // identical in the box above. Whoever is deciding whether to trust it needs
    // to see which they are looking at.
    setup([], {
      manifest: 'docker compose up -d',
      evidence: 'not executed — read from infrastructure/docker-compose.yml',
    })
    expect(screen.getByText(/not executed/i)).toBeInTheDocument()
  })

  it('says nobody stated it rather than leaving the line blank', () => {
    setup([], { manifest: 'docker compose up -d' })
    expect(screen.getByText(/not stated by whoever recorded it/i)).toBeInTheDocument()
  })

  it('shows no provenance line when there is no recipe to qualify', () => {
    setup([])
    expect(screen.queryByText(/how this was established/i)).toBeNull()
  })

  it('renders the recorded checks one per line for editing', () => {
    setup([], { checks: ['tests pass — `./mvnw test`', 'the build is clean'] })
    // Asserted on the element's value, not through getByDisplayValue: that matcher normalises
    // whitespace, so it cannot tell two lines from one.
    const box = screen.getByPlaceholderText(/mvnw -pl core test/) as HTMLTextAreaElement
    expect(box.value).toBe('tests pass — `./mvnw test`\nthe build is clean')
  })

  it('shows how the checks were established', () => {
    setup([], {
      checks: ['tests pass — `./mvnw test`'],
      checksEvidence: 'ran it; 412 tests, 0 failures',
    })
    expect(screen.getByText(/412 tests/)).toBeInTheDocument()
  })

  it('distinguishes the project recipe from directory checks in the checkpoint', () => {
    setup([])
    expect(screen.getByText(/project.s reference checks/i)).toHaveTextContent(
      'The completion checklist uses checks recorded for the changed directories',
    )
  })

  it('shows no check provenance line when nothing is recorded', () => {
    setup([])
    expect(screen.queryByText(/how these were established/i)).toBeNull()
  })

  it('saves the checks as lines, dropping the blank ones', () => {
    setup([], { checks: ['tests pass'] })

    fireEvent.change(screen.getByDisplayValue('tests pass'), {
      target: { value: 'tests pass\n\n   \nthe build is clean' },
    })
    fireEvent.click(screen.getByRole('button', { name: /save checks/i }))

    expect(saveChecks).toHaveBeenCalledWith(
      ['tests pass', 'the build is clean'],
      expect.anything(),
    )
  })

  it('renders a value the server sent in the wrong shape without breaking', () => {
    // The settings blob is free-form, so a hand-written PATCH can leave a string where both
    // writers put a list. An absent field and an odd one must both read as text in the box
    // rather than crashing the settings page.
    mockSecrets.mockReturnValue({ data: { secrets: [] } })
    mockContext.mockReturnValue({
      project: { id: 'p-1', settings: { check_commands: 'tests pass' } },
      canManage: true,
    })
    render(<ProjectDeploymentSettings />)
    expect(screen.getByDisplayValue('tests pass')).toBeInTheDocument()
  })

  it('guides the user when nothing is configured', () => {
    setup([])
    expect(screen.getByText(/a gitignored \.env usually belongs here/i)).toBeInTheDocument()
    expect(screen.getByText(/licence key or an API token/i)).toBeInTheDocument()
  })
})
