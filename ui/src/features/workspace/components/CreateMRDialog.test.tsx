import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import type { PremergeQualitySummary } from '@/features/workspace/lib/format-premerge-quality'
import { CreateMRDialog } from './CreateMRDialog'


// T8.4 — exercise the Create MR dialog form: open/close, default
// seeding, validation (empty title, empty target, target == source),
// error rendering, submit invocation.  Mutation state is supplied by
// the caller (CommitBottomBar) — tests inject simple props rather
// than reach for QueryClient.


function renderDialog(overrides: Partial<React.ComponentProps<typeof CreateMRDialog>> = {}) {
  const onClose = vi.fn()
  const onSubmit = vi.fn()
  const props = {
    open: true,
    sourceBranch: 'feat-foo',
    isPending: false,
    onClose,
    onSubmit,
    ...overrides,
  }
  render(<CreateMRDialog {...props} />)
  return { onClose, onSubmit }
}


describe('CreateMRDialog — open / close', () => {
  it('does not render content when open=false', () => {
    renderDialog({ open: false })
    expect(
      document.body.querySelector('[data-testid="create-mr-dialog"]'),
    ).toBeNull()
  })

  it('renders content when open=true', () => {
    renderDialog()
    expect(
      document.body.querySelector('[data-testid="create-mr-dialog"]'),
    ).not.toBeNull()
  })

  it('fires onClose when the dialog close (×) button is clicked', () => {
    const { onClose } = renderDialog()
    const dialog = document.body.querySelector('[data-testid="create-mr-dialog"]') as HTMLElement
    fireEvent.click(within(dialog).getByRole('button', { name: 'Close' }))
    expect(onClose).toHaveBeenCalledOnce()
  })

  it('fires onClose when the cancel button is clicked', () => {
    const { onClose } = renderDialog()
    fireEvent.click(
      document.body.querySelector(
        '[data-testid="create-mr-dialog-cancel"]',
      ) as HTMLElement,
    )
    expect(onClose).toHaveBeenCalledOnce()
  })
})


describe('CreateMRDialog — seeded defaults', () => {
  it('seeds title from defaultTitle prop on open', () => {
    renderDialog({
      defaultTitle: 'feat(scope): summary',
      defaultTargetBranch: 'main',
    })
    const titleInput = document.body.querySelector(
      '[data-testid="create-mr-dialog-title"]',
    ) as HTMLInputElement
    expect(titleInput.value).toBe('feat(scope): summary')
  })

  it('seeds target from defaultTargetBranch prop on open', () => {
    renderDialog({
      defaultTitle: 't',
      defaultTargetBranch: 'develop',
    })
    const targetInput = document.body.querySelector(
      '[data-testid="create-mr-dialog-target"]',
    ) as HTMLInputElement
    expect(targetInput.value).toBe('develop')
  })

  it('description starts empty', () => {
    renderDialog({ defaultTitle: 't', defaultTargetBranch: 'main' })
    const desc = document.body.querySelector(
      '[data-testid="create-mr-dialog-description"]',
    ) as HTMLTextAreaElement
    expect(desc.value).toBe('')
  })

  it('falls back to "main" when defaultTargetBranch is omitted', () => {
    renderDialog()
    const targetInput = document.body.querySelector(
      '[data-testid="create-mr-dialog-target"]',
    ) as HTMLInputElement
    expect(targetInput.value).toBe('main')
  })

  it('shows source → target arrow with current values', () => {
    renderDialog({
      defaultTitle: 't',
      defaultTargetBranch: 'release/2026.05',
      sourceBranch: 'feat-x',
    })
    const echo = document.body.querySelector(
      '[data-testid="create-mr-dialog-target-echo"]',
    ) as HTMLElement
    expect(echo).toHaveTextContent('release/2026.05')
  })
})


describe('CreateMRDialog — validation', () => {
  it('disables submit when title is empty', () => {
    renderDialog({ defaultTitle: '', defaultTargetBranch: 'main' })
    const submit = document.body.querySelector(
      '[data-testid="create-mr-dialog-submit"]',
    ) as HTMLButtonElement
    expect(submit).toBeDisabled()
  })

  it('disables submit when target is empty', () => {
    renderDialog({ defaultTitle: 'feat: foo', defaultTargetBranch: '' })
    const submit = document.body.querySelector(
      '[data-testid="create-mr-dialog-submit"]',
    ) as HTMLButtonElement
    expect(submit).toBeDisabled()
  })

  it('disables submit when target equals source', () => {
    renderDialog({
      defaultTitle: 'feat: foo',
      sourceBranch: 'main',
      defaultTargetBranch: 'main',
    })
    const submit = document.body.querySelector(
      '[data-testid="create-mr-dialog-submit"]',
    ) as HTMLButtonElement
    expect(submit).toBeDisabled()
  })

  it('shows the same-branch warning when target == source', () => {
    renderDialog({
      defaultTitle: 'feat: foo',
      sourceBranch: 'main',
      defaultTargetBranch: 'main',
    })
    expect(
      document.body.querySelector(
        '[data-testid="create-mr-dialog-same-branch-warning"]',
      ),
    ).not.toBeNull()
  })

  it('enables submit with valid title + non-source target', () => {
    renderDialog({ defaultTitle: 'feat: foo', defaultTargetBranch: 'main' })
    const submit = document.body.querySelector(
      '[data-testid="create-mr-dialog-submit"]',
    ) as HTMLButtonElement
    expect(submit).not.toBeDisabled()
  })

  it('disables submit while isPending is true', () => {
    renderDialog({
      defaultTitle: 'feat: foo',
      defaultTargetBranch: 'main',
      isPending: true,
    })
    const submit = document.body.querySelector(
      '[data-testid="create-mr-dialog-submit"]',
    ) as HTMLButtonElement
    expect(submit).toBeDisabled()
  })

  it('flips submit label to "opening" while pending', () => {
    renderDialog({
      defaultTitle: 'feat: foo',
      defaultTargetBranch: 'main',
      isPending: true,
    })
    const submit = document.body.querySelector(
      '[data-testid="create-mr-dialog-submit"]',
    ) as HTMLElement
    expect(submit).toHaveTextContent(/opening/i)
  })
})


describe('CreateMRDialog — submit', () => {
  it('fires onSubmit with trimmed values from the form', () => {
    const { onSubmit } = renderDialog({
      defaultTitle: '  feat: foo  ',
      defaultTargetBranch: 'develop',
    })
    fireEvent.change(
      document.body.querySelector(
        '[data-testid="create-mr-dialog-description"]',
      ) as HTMLTextAreaElement,
      { target: { value: '  body  ' } },
    )
    fireEvent.click(
      document.body.querySelector(
        '[data-testid="create-mr-dialog-submit"]',
      ) as HTMLElement,
    )
    expect(onSubmit).toHaveBeenCalledOnce()
    expect(onSubmit).toHaveBeenCalledWith({
      title: 'feat: foo',
      description: 'body',
      target_branch: 'develop',
    })
  })

  it('does NOT fire onSubmit when validation fails (empty title)', () => {
    const { onSubmit } = renderDialog({
      defaultTitle: '',
      defaultTargetBranch: 'main',
    })
    fireEvent.click(
      document.body.querySelector(
        '[data-testid="create-mr-dialog-submit"]',
      ) as HTMLElement,
    )
    expect(onSubmit).not.toHaveBeenCalled()
  })

  it('reflects user-edited values in the next submit', () => {
    const { onSubmit } = renderDialog({
      defaultTitle: 'feat: original',
      defaultTargetBranch: 'main',
    })
    fireEvent.change(
      document.body.querySelector(
        '[data-testid="create-mr-dialog-title"]',
      ) as HTMLInputElement,
      { target: { value: 'feat: edited' } },
    )
    fireEvent.click(
      document.body.querySelector(
        '[data-testid="create-mr-dialog-submit"]',
      ) as HTMLElement,
    )
    expect(onSubmit).toHaveBeenCalledWith({
      title: 'feat: edited',
      description: '',
      target_branch: 'main',
    })
  })
})


describe('CreateMRDialog — error display', () => {
  it('renders the error banner when errorMessage is set', () => {
    renderDialog({
      defaultTitle: 'feat: foo',
      defaultTargetBranch: 'main',
      errorMessage: 'forge unreachable',
    })
    const banner = screen.getByTestId('create-mr-dialog-error')
    expect(banner).toHaveTextContent(/forge unreachable/)
    expect(banner).toHaveAttribute('role', 'alert')
  })

  it('omits the error banner when errorMessage is undefined', () => {
    renderDialog({
      defaultTitle: 'feat: foo',
      defaultTargetBranch: 'main',
    })
    expect(
      document.body.querySelector('[data-testid="create-mr-dialog-error"]'),
    ).toBeNull()
  })
})


describe('CreateMRDialog — pre-merge quality (T11.6.followup-a)', () => {
  const clean: PremergeQualitySummary = {
    introduced: 0, resolved: 2, taskSmells: 3, mainSmells: 5,
    deltaAvailable: true, computedAt: '2026-05-30T10:00:00Z',
  }
  const regressed: PremergeQualitySummary = {
    introduced: 2, resolved: 0, taskSmells: 7, mainSmells: 5,
    deltaAvailable: true, computedAt: '2026-05-30T10:00:00Z',
  }

  it('shows the empty hint when no cached analysis (qualitySummary null)', () => {
    renderDialog({ qualitySummary: null })
    expect(screen.getByTestId('create-mr-dialog-quality-empty')).toBeInTheDocument()
    expect(screen.queryByTestId('create-mr-dialog-quality-pill')).not.toBeInTheDocument()
  })

  it('shows the verdict readout with signed counters when a cached report exists', () => {
    renderDialog({ qualitySummary: regressed })
    // Verdict pill: regression tone + introduced/resolved counters.
    const pill = screen.getByTestId('create-mr-dialog-quality-pill')
    expect(pill).toHaveAttribute('data-tone', 'regressed')
    expect(pill).toHaveTextContent('2')
    expect(pill).toHaveTextContent('introduced')
    expect(pill).toHaveTextContent('resolved')
    // Branch-vs-main absolute counts live in their own readout.
    const counts = screen.getByTestId('create-mr-dialog-quality-counts')
    expect(counts).toHaveTextContent('7') // branch
    expect(counts).toHaveTextContent('5') // main
  })

  it('marks a clean report (nothing introduced) with the clean tone', () => {
    renderDialog({ qualitySummary: clean })
    expect(screen.getByTestId('create-mr-dialog-quality-pill')).toHaveAttribute(
      'data-tone',
      'clean',
    )
  })

  it('append-to-description embeds the markdown summary and shows the appended state', () => {
    renderDialog({ qualitySummary: clean })
    const textarea = screen.getByTestId('create-mr-dialog-description') as HTMLTextAreaElement
    expect(textarea.value).toBe('')

    fireEvent.click(screen.getByTestId('create-mr-dialog-quality-append'))

    expect(textarea.value).toContain('## Pre-merge quality (AI Council)')
    expect(textarea.value).toContain('Introduced: **0** · Resolved: **2**')
    const btn = screen.getByTestId('create-mr-dialog-quality-append')
    expect(btn).toHaveTextContent(/appended/i)
    expect(btn).toBeDisabled()
  })

  it('is advisory — never blocks submit', () => {
    const { onSubmit } = renderDialog({
      qualitySummary: regressed,
      defaultTitle: 'feat: x',
      defaultTargetBranch: 'main',
    })
    fireEvent.click(screen.getByTestId('create-mr-dialog-submit'))
    expect(onSubmit).toHaveBeenCalledOnce()
  })
})
