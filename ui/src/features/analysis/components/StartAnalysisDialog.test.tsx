import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import type { AnalysisSource, Project } from '@/types/api'

const startMutate = vi.fn().mockResolvedValue({ job_id: 'j1' })
const settingsMutate = vi.fn().mockResolvedValue({})
const sourcesState: { sources: AnalysisSource[] } = { sources: [] }
const projectState: { project: Project | undefined } = { project: undefined }

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('react-router', () => ({ useNavigate: () => vi.fn() }))

vi.mock('../api/use-start-analysis', () => ({
  useStartAnalysis: () => ({ mutateAsync: startMutate, isPending: false }),
}))
vi.mock('../api/use-analysis-sources', () => ({
  useAnalysisSources: () => ({ data: { sources: sourcesState.sources, total: sourcesState.sources.length } }),
}))
vi.mock('@/features/projects/api/use-project', () => ({
  useProject: () => ({ data: projectState.project }),
}))
vi.mock('@/features/projects/api/use-update-project-settings', () => ({
  useUpdateProjectSettings: () => ({ mutateAsync: settingsMutate, isPending: false }),
}))

import { StartAnalysisDialog } from './StartAnalysisDialog'

const NATIVE: AnalysisSource = {
  source_id: 'ai-council', name: 'AI Council', kind: 'native', finding_count: 0,
}
const SONAR: AnalysisSource = {
  source_id: 'sonarqube', name: 'SonarQube', kind: 'external',
  edition: 'community', finding_count: 12,
}

function renderDialog() {
  return render(<StartAnalysisDialog projectId="p1" open onOpenChange={vi.fn()} />)
}

beforeEach(() => {
  startMutate.mockClear()
  settingsMutate.mockClear()
  sourcesState.sources = []
  projectState.project = undefined
})

describe('StartAnalysisDialog layer selection', () => {
  // `allLayers` is the canonical order the backend names its steps in — it is
  // NOT alphabetical (Data sits third, L4 after L6). Re-adding a layer used to
  // run the whole selection through a bare `.sort()`, which shipped
  // `Data, L1, L10, L2, ...` on the wire. The broken version can answer wrongly
  // here because the assertion is on the ORDER, not the membership.
  it('keeps the selection in canonical layer order when a layer is re-added', async () => {
    sourcesState.sources = [NATIVE]
    renderDialog()
    fireEvent.click(screen.getByText('L1')) // deselect
    fireEvent.click(screen.getByText('L3')) // deselect
    fireEvent.click(screen.getByText('L1')) // re-add
    fireEvent.click(screen.getByRole('button', { name: 'Start Analysis' }))
    await waitFor(() => expect(startMutate).toHaveBeenCalled())
    expect(startMutate.mock.calls[0][0].layers).toEqual([
      'L1', 'L2', 'Data', 'L5', 'L6', 'L4', 'L7', 'L8', 'L9', 'L10',
    ])
  })
})

describe('StartAnalysisDialog source selector (phase 2.1)', () => {
  it('hides the engines section when no external source exists (optionality)', () => {
    sourcesState.sources = [NATIVE]
    renderDialog()
    expect(screen.queryByText('Analysis engines')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Start Analysis' })).toBeInTheDocument()
  })

  it('shows the engines section + external toggle when an external source exists', () => {
    sourcesState.sources = [NATIVE, SONAR]
    renderDialog()
    expect(screen.getByText('Analysis engines')).toBeInTheDocument()
    expect(screen.getByText('SonarQube')).toBeInTheDocument()
    // reflects the persisted opt-in (none yet → unchecked)
    expect(screen.getByLabelText('SonarQube')).toHaveAttribute('aria-checked', 'false')
  })

  it('reflects the persisted per-project opt-in', () => {
    sourcesState.sources = [NATIVE, SONAR]
    projectState.project = {
      id: 'p1', name: 'demo', repository_url: null, languages: [], description: null,
      settings: { analysis_sources: { sonarqube: { enabled: true } } },
    }
    renderDialog()
    expect(screen.getByLabelText('SonarQube')).toHaveAttribute('aria-checked', 'true')
  })

  it('persists the external opt-in before starting when an external source exists', async () => {
    sourcesState.sources = [NATIVE, SONAR]
    renderDialog()
    fireEvent.click(screen.getByLabelText('SonarQube')) // toggle on
    fireEvent.click(screen.getByRole('button', { name: 'Start Analysis' }))
    await waitFor(() => expect(startMutate).toHaveBeenCalled())
    expect(settingsMutate).toHaveBeenCalledWith({
      analysis_sources: {
        sonarqube: { enabled: true, build_command: '', scan_exclusions: '' },
      },
    })
  })

  it('does NOT touch settings when there is no external source (optionality)', async () => {
    sourcesState.sources = [NATIVE]
    renderDialog()
    fireEvent.click(screen.getByRole('button', { name: 'Start Analysis' }))
    await waitFor(() => expect(startMutate).toHaveBeenCalled())
    expect(settingsMutate).not.toHaveBeenCalled()
  })

  it('shows the build command field only for an enabled external source', () => {
    sourcesState.sources = [NATIVE, SONAR]
    renderDialog()
    // Disabled by default → no build command field.
    expect(screen.queryByLabelText(/build command/i)).not.toBeInTheDocument()
    fireEvent.click(screen.getByLabelText('SonarQube')) // enable
    expect(screen.getByLabelText(/build command/i)).toBeInTheDocument()
  })

  it('reflects the persisted build_command', () => {
    sourcesState.sources = [NATIVE, SONAR]
    projectState.project = {
      id: 'p1', name: 'demo', repository_url: null, languages: [], description: null,
      settings: {
        analysis_sources: {
          sonarqube: { enabled: true, build_command: 'dotnet build App/App.csproj' },
        },
      },
    }
    renderDialog()
    expect(screen.getByLabelText(/build command/i)).toHaveValue('dotnet build App/App.csproj')
  })

  it('persists an edited build_command on start', async () => {
    sourcesState.sources = [NATIVE, SONAR]
    renderDialog()
    fireEvent.click(screen.getByLabelText('SonarQube')) // enable → field appears
    fireEvent.change(screen.getByLabelText(/build command/i), {
      target: { value: '  dotnet build src/App.csproj  ' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Start Analysis' }))
    await waitFor(() => expect(startMutate).toHaveBeenCalled())
    expect(settingsMutate).toHaveBeenCalledWith({
      analysis_sources: {
        sonarqube: {
          enabled: true,
          build_command: 'dotnet build src/App.csproj',
          scan_exclusions: '',
        },
      },
    })
  })

  it('reflects the persisted scan_exclusions', () => {
    sourcesState.sources = [NATIVE, SONAR]
    projectState.project = {
      id: 'p1', name: 'demo', repository_url: null, languages: [], description: null,
      settings: {
        analysis_sources: {
          sonarqube: { enabled: true, scan_exclusions: 'tests/reference/**' },
        },
      },
    }
    renderDialog()
    expect(screen.getByLabelText(/scan exclusions/i)).toHaveValue('tests/reference/**')
  })

  it('persists edited scan_exclusions on start', async () => {
    sourcesState.sources = [NATIVE, SONAR]
    renderDialog()
    fireEvent.click(screen.getByLabelText('SonarQube')) // enable → fields appear
    fireEvent.change(screen.getByLabelText(/scan exclusions/i), {
      target: { value: '  tests/reference/**, vendor/**  ' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Start Analysis' }))
    await waitFor(() => expect(startMutate).toHaveBeenCalled())
    expect(settingsMutate).toHaveBeenCalledWith({
      analysis_sources: {
        sonarqube: {
          enabled: true,
          build_command: '',
          scan_exclusions: 'tests/reference/**, vendor/**',
        },
      },
    })
  })

  it('clearing scan_exclusions persists the empty value', async () => {
    sourcesState.sources = [NATIVE, SONAR]
    projectState.project = {
      id: 'p1', name: 'demo', repository_url: null, languages: [], description: null,
      settings: {
        analysis_sources: {
          sonarqube: { enabled: true, scan_exclusions: 'vendor/**' },
        },
      },
    }
    renderDialog()
    fireEvent.change(screen.getByLabelText(/scan exclusions/i), { target: { value: '' } })
    fireEvent.click(screen.getByRole('button', { name: 'Start Analysis' }))
    await waitFor(() => expect(startMutate).toHaveBeenCalled())
    expect(settingsMutate).toHaveBeenCalledWith({
      analysis_sources: {
        sonarqube: { enabled: true, build_command: '', scan_exclusions: '' },
      },
    })
  })
})
