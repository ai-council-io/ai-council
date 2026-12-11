import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'

const mockMutate = vi.fn()
const mockToastSuccess = vi.fn()
const mockToastError = vi.fn()

const mutationState = {
  isPending: false,
}

vi.mock('sonner', () => ({
  toast: {
    success: (...args: unknown[]) => mockToastSuccess(...args),
    error: (...args: unknown[]) => mockToastError(...args),
  },
}))

vi.mock('../api/use-export-knowledge', () => ({
  useExportKnowledge: () => ({
    isPending: mutationState.isPending,
    mutate: mockMutate,
  }),
}))

import { ProjectExportSection } from './ProjectExportSection'

beforeEach(() => {
  mockMutate.mockReset()
  mockToastSuccess.mockReset()
  mockToastError.mockReset()
  mutationState.isPending = false
})

describe('ProjectExportSection', () => {
  it('renders the export card with the description', () => {
    render(<ProjectExportSection projectId="p-1" canManage />)
    expect(screen.getByText(/Export Knowledge/)).toBeInTheDocument()
    expect(
      screen.getByText(/canonical JSON bundle/i),
    ).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: /Download bundle/i }),
    ).toBeEnabled()
  })

  it('invokes the mutation with the project id on click', () => {
    render(<ProjectExportSection projectId="p-42" canManage />)
    fireEvent.click(screen.getByRole('button', { name: /Download bundle/i }))
    expect(mockMutate).toHaveBeenCalledTimes(1)
    const [request, options] = mockMutate.mock.calls[0]
    expect(request).toEqual({ projectId: 'p-42', includeAllDrafts: false })
    expect(options).toMatchObject({
      onSuccess: expect.any(Function),
      onError: expect.any(Function),
    })
  })

  it('fires success toast with counts and filename', () => {
    render(<ProjectExportSection projectId="p-1" canManage />)
    fireEvent.click(screen.getByRole('button', { name: /Download bundle/i }))
    const { onSuccess } = mockMutate.mock.calls[0][1]
    onSuccess({
      filename: 'ai-council-knowledge-foo-12345678-20260526.json',
      conventionCount: 9,
      knowledgeCount: 14,
      byteSize: 200_000,
      withheld: [],
    })
    expect(mockToastSuccess).toHaveBeenCalledWith(
      expect.stringContaining('9 conventions'),
      expect.objectContaining({
        description: expect.stringContaining(
          'ai-council-knowledge-foo-12345678-20260526.json',
        ),
      }),
    )
  })

  it('says what the export withheld, in the same toast as what it kept', () => {
    // Told only the kept counts, an operator reads the bundle as a complete
    // copy of the project — it is not: a portable export leaves out deleted
    // entries and knowledge that lives only on unlanded branch work.
    render(<ProjectExportSection projectId="p-1" canManage />)
    fireEvent.click(screen.getByRole('button', { name: /Download bundle/i }))
    const { onSuccess } = mockMutate.mock.calls[0][1]
    onSuccess({
      filename: 'b.json',
      conventionCount: 9,
      knowledgeCount: 14,
      byteSize: 200_000,
      withheld: [
        { reason: 'convention_deleted_by_operator', count: 2 },
        { reason: 'knowledge_on_unlanded_branch', count: 5 },
      ],
    })
    expect(mockToastSuccess).toHaveBeenCalledWith(
      expect.any(String),
      expect.objectContaining({
        description: expect.stringContaining(
          'withheld: 2 convention deleted by operator, ' +
            '5 knowledge on unlanded branch',
        ),
      }),
    )
  })

  it('says nothing about withholding when nothing was withheld', () => {
    // Control case: the mention must not appear on every export, or it stops
    // carrying information.
    render(<ProjectExportSection projectId="p-1" canManage />)
    fireEvent.click(screen.getByRole('button', { name: /Download bundle/i }))
    const { onSuccess } = mockMutate.mock.calls[0][1]
    onSuccess({
      filename: 'b.json',
      conventionCount: 9,
      knowledgeCount: 14,
      byteSize: 200_000,
      withheld: [],
    })
    const description = mockToastSuccess.mock.calls[0][1].description as string
    expect(description).not.toContain('withheld')
  })

  it('fires error toast with 404 hint for missing project', () => {
    render(<ProjectExportSection projectId="p-1" canManage />)
    fireEvent.click(screen.getByRole('button', { name: /Download bundle/i }))
    const { onError } = mockMutate.mock.calls[0][1]
    onError({ response: { status: 404 } })
    expect(mockToastError).toHaveBeenCalledWith(
      expect.stringContaining('not found'),
    )
  })

  it('fires error toast with 503 hint for unavailable pipeline', () => {
    render(<ProjectExportSection projectId="p-1" canManage />)
    fireEvent.click(screen.getByRole('button', { name: /Download bundle/i }))
    const { onError } = mockMutate.mock.calls[0][1]
    onError({ response: { status: 503 } })
    expect(mockToastError).toHaveBeenCalledWith(
      expect.stringContaining('unavailable'),
    )
  })

  it('disables button while pending', () => {
    mutationState.isPending = true
    render(<ProjectExportSection projectId="p-1" canManage />)
    expect(
      screen.getByRole('button', { name: /Exporting/i }),
    ).toBeDisabled()
  })

  // The gateway answers a non-owner with 404 (existence hiding), so a visible
  // button could only ever produce a baffling "not found".
  it('hides the download for a viewer but still explains what backup is', () => {
    render(<ProjectExportSection projectId="p-1" canManage={false} />)
    expect(screen.getByText(/Export Knowledge/i)).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: /download bundle/i }),
    ).not.toBeInTheDocument()
  })
})

describe('the all-drafts switch (AF-123)', () => {
  it('is absent for an operator who may not use it', () => {
    // Not merely disabled: a control nobody may use is noise, and clicking it
    // would only produce a 403 the operator can do nothing about.
    render(<ProjectExportSection projectId="p-42" canManage />)
    expect(screen.queryByText(/Include everyone's drafts/i)).toBeNull()
  })

  it('sends the flag once the operator turns it on', () => {
    render(
      <ProjectExportSection projectId="p-42" canManage canExportAllDrafts />,
    )
    fireEvent.click(screen.getByRole('switch'))
    fireEvent.click(screen.getByRole('button', { name: /Download bundle/i }))

    expect(mockMutate.mock.calls[0][0]).toEqual({
      projectId: 'p-42',
      includeAllDrafts: true,
    })
  })

  it('defaults to off even when the operator may use it', () => {
    // The control case for the one above: handing over other people's notes
    // has to be a decision, never the default an operator inherits.
    render(
      <ProjectExportSection projectId="p-42" canManage canExportAllDrafts />,
    )
    fireEvent.click(screen.getByRole('button', { name: /Download bundle/i }))

    expect(mockMutate.mock.calls[0][0]).toEqual({
      projectId: 'p-42',
      includeAllDrafts: false,
    })
  })

  it('says so in the toast when the bundle carries them', () => {
    render(
      <ProjectExportSection projectId="p-42" canManage canExportAllDrafts />,
    )
    fireEvent.click(screen.getByRole('button', { name: /Download bundle/i }))
    const [, options] = mockMutate.mock.calls[0]
    ;(options as { onSuccess: (r: unknown) => void }).onSuccess({
      filename: 'bundle.json',
      conventionCount: 1,
      knowledgeCount: 2,
      byteSize: 10,
      withheld: [],
      allDrafts: true,
    })

    const [, detail] = mockToastSuccess.mock.calls[0] as [
      string,
      { description: string },
    ]
    expect(detail.description).toMatch(/private drafts/i)
  })
})
