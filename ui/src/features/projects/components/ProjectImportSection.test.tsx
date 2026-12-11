import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'

const mockMutate = vi.fn()
const mockToastError = vi.fn()

const mutationState = { isPending: false }
const runState: { run: Record<string, unknown> | undefined; asked: [string, string][] } = {
  run: undefined,
  asked: [],
}

vi.mock('sonner', () => ({
  toast: {
    success: vi.fn(),
    error: (...args: unknown[]) => mockToastError(...args),
  },
}))

vi.mock('../api/use-import-knowledge', () => ({
  useImportKnowledge: () => ({
    isPending: mutationState.isPending,
    mutate: mockMutate,
  }),
}))

vi.mock('@/features/transfer/api/use-knowledge-import-run', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/features/transfer/api/use-knowledge-import-run')>()
  return {
    ...actual,
    useKnowledgeImportRun: (projectId: string, runId: string) => {
      runState.asked.push([projectId, runId])
      return { data: runId ? runState.run : undefined }
    },
  }
})

import { ProjectImportSection } from './ProjectImportSection'

function selectFile(): File {
  const input = screen.getByTestId('import-bundle-input') as HTMLInputElement
  const file = new File(['{"format_version":"1.3"}'], 'bundle.json', {
    type: 'application/json',
  })
  fireEvent.change(input, { target: { files: [file] } })
  return file
}

function running(done: number, total: number) {
  return {
    run_id: 'run-1', state: 'RUNNING', kind: 'import', phase: 'importing',
    entries_done: done, entries_total: total, result: null, copy: null, failure_reason: '',
  }
}

beforeEach(() => {
  mockMutate.mockReset()
  mockToastError.mockReset()
  mutationState.isPending = false
  runState.run = undefined
  runState.asked = []
  window.localStorage.clear()
})

describe('ProjectImportSection', () => {
  it('renders the import card with the no-duplicate description', () => {
    render(<ProjectImportSection projectId="p-1" canManage />)
    expect(screen.getByText(/Import Knowledge/)).toBeInTheDocument()
    expect(screen.getByText(/never duplicated/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Upload bundle/i })).toBeEnabled()
  })

  it('starts the import with the chosen file, then follows the run it was given', () => {
    runState.run = running(1640, 3361)
    const { rerender } = render(<ProjectImportSection projectId="p-42" canManage />)
    const file = selectFile()
    expect(mockMutate).toHaveBeenCalledTimes(1)
    const [arg, options] = mockMutate.mock.calls[0]
    expect(arg).toBe(file)
    options.onSuccess(running(0, 0))
    rerender(<ProjectImportSection projectId="p-42" canManage />)
    expect(runState.asked).toContainEqual(['p-42', 'run-1'])
    expect(screen.getByRole('status')).toHaveTextContent('Importing')
    expect(screen.getByRole('status')).toHaveTextContent('1,640 of 3,361 entries')
    // A second upload while one runs would only re-attach; the button says so by being off.
    expect(screen.getByRole('button', { name: /Upload bundle/i })).toBeDisabled()
  })

  it('finds the run again after the page was left', () => {
    window.localStorage.setItem('ai-council-knowledge-import-run:p-7', 'run-1')
    runState.run = running(10, 20)
    render(<ProjectImportSection projectId="p-7" canManage />)
    expect(runState.asked).toContainEqual(['p-7', 'run-1'])
    expect(screen.getByRole('status')).toHaveTextContent('10 of 20 entries')
  })

  it('fires error toast with the parser detail for an invalid bundle', () => {
    render(<ProjectImportSection projectId="p-1" canManage />)
    selectFile()
    const { onError } = mockMutate.mock.calls[0][1]
    onError({
      response: { status: 400, data: { detail: 'UnsupportedFormatVersion: bad' } },
    })
    expect(mockToastError).toHaveBeenCalledWith(expect.stringContaining('UnsupportedFormatVersion'))
  })

  it('disables the button while the upload is in flight', () => {
    mutationState.isPending = true
    render(<ProjectImportSection projectId="p-1" canManage />)
    expect(screen.getByRole('button', { name: /Uploading/i })).toBeDisabled()
  })

  it('hides the upload (and its file input) for a viewer', () => {
    render(<ProjectImportSection projectId="p-1" canManage={false} />)
    expect(screen.getByText(/Import Knowledge/i)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /upload bundle/i })).not.toBeInTheDocument()
    expect(screen.queryByTestId('import-bundle-input')).not.toBeInTheDocument()
  })
})
