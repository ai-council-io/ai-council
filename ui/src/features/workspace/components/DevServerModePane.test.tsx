import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'

import { DevServerModePane } from './DevServerModePane'
import type { DevServerResponse } from '@/types/api'

// Mock the data hooks so we can drive the pane's branches without a
// QueryClient or any network.  The pane shape is:
//   - state-machine renderer (5 statuses)
//   - iframe + open-link only when status='running'
//   - Start button triggers a dialog; confirm fires the mutation
//   - Stop button fires the mutation immediately

// vi.mock hoists ABOVE imports — use vi.hoisted so the mock factories
// can reference the captured fns at module-eval time.
const {
  mockUseDevServer, mockUseStartDevServer, mockUseStopDevServer,
  mockToastError, mockToastInfo,
} = vi.hoisted(() => ({
  mockUseDevServer: vi.fn(),
  mockUseStartDevServer: vi.fn(),
  mockUseStopDevServer: vi.fn(),
  mockToastError: vi.fn(),
  mockToastInfo: vi.fn(),
}))

vi.mock('@/features/workspace/api/use-dev-server', () => ({
  useDevServer: (...args: unknown[]) => mockUseDevServer(...args),
  useStartDevServer: () => mockUseStartDevServer(),
  useStopDevServer: () => mockUseStopDevServer(),
}))

vi.mock('sonner', () => ({
  toast: { error: mockToastError, info: mockToastInfo, success: vi.fn() },
}))


function makeRow(overrides: Partial<DevServerResponse> = {}): DevServerResponse {
  return {
    task_id: 't-1',
    vm_id: 'vm-1',
    port: 0,
    pid: 0,
    status: 'not_registered',
    started_at: 0,
    updated_at: 0,
    exit_code: 0,
    error_message: '',
    preview_url: '',
    container_host: '',
    entrypoints: [],
    ...overrides,
  }
}


function setupHooks(
  data: DevServerResponse | undefined,
  opts: {
    isLoading?: boolean
    isError?: boolean
    error?: Error
    startMutate?: ReturnType<typeof vi.fn>
    startPending?: boolean
    stopMutate?: ReturnType<typeof vi.fn>
    stopPending?: boolean
  } = {},
) {
  const startMutate = opts.startMutate ?? vi.fn()
  const stopMutate = opts.stopMutate ?? vi.fn()
  mockUseDevServer.mockReturnValue({
    data, isLoading: opts.isLoading ?? false,
    isError: opts.isError ?? false,
    error: opts.error,
  })
  mockUseStartDevServer.mockReturnValue({
    mutate: startMutate, isPending: opts.startPending ?? false,
  })
  mockUseStopDevServer.mockReturnValue({
    mutate: stopMutate, isPending: opts.stopPending ?? false,
  })
  return { startMutate, stopMutate }
}


describe('DevServerModePane', () => {
  beforeEach(() => {
    mockUseDevServer.mockReset()
    mockUseStartDevServer.mockReset()
    mockUseStopDevServer.mockReset()
    mockToastError.mockReset()
    mockToastInfo.mockReset()
  })

  it('renders loading state when hook is loading', () => {
    setupHooks(undefined, { isLoading: true })
    render(<DevServerModePane taskId="t-1" vmId="vm-1" active />)
    expect(screen.getByTestId('dev-server-loading')).toBeInTheDocument()
  })

  it('renders error state with the underlying message', () => {
    setupHooks(undefined, {
      isError: true,
      error: new Error('gateway down'),
    })
    render(<DevServerModePane taskId="t-1" vmId="vm-1" active />)
    const errEl = screen.getByTestId('dev-server-error')
    expect(errEl.textContent).toContain('gateway down')
  })

  it('renders empty state with start button when not_registered', () => {
    setupHooks(makeRow())
    render(<DevServerModePane taskId="t-1" vmId="vm-1" active />)
    expect(
      screen.getByTestId('dev-server-status-not_registered'),
    ).toBeInTheDocument()
    expect(screen.getByTestId('dev-server-start-btn')).toBeInTheDocument()
    // No iframe, no stop button.
    expect(screen.queryByTestId('dev-server-iframe')).toBeNull()
    expect(screen.queryByTestId('dev-server-stop-btn')).toBeNull()
  })

  it('renders starting state with both lifecycle buttons hidden', () => {
    // T10.4.followup-e: Stop is no longer offered during the 5s
    // bind-verification window — the orchestrator pre-flight check
    // would FAILED_PRECONDITION it anyway and an enabled-but-rejected
    // button reads as a UX bug.  Pin both Start (already hidden) and
    // Stop (newly hidden) so the row is read-only while ``starting``.
    setupHooks(makeRow({ status: 'starting' }))
    render(<DevServerModePane taskId="t-1" vmId="vm-1" active />)
    expect(
      screen.getByTestId('dev-server-status-starting'),
    ).toBeInTheDocument()
    expect(screen.getByTestId('dev-server-starting-state')).toBeInTheDocument()
    expect(screen.queryByTestId('dev-server-stop-btn')).toBeNull()
    expect(screen.queryByTestId('dev-server-start-btn')).toBeNull()
  })

  it('renders iframe and open-link when running', () => {
    setupHooks(makeRow({
      status: 'running', port: 30000, pid: 1234,
      preview_url: 'http://t-1.preview.localhost',
    }))
    render(<DevServerModePane taskId="t-1" vmId="vm-1" active />)
    const iframe = screen.getByTestId('dev-server-iframe') as HTMLIFrameElement
    expect(iframe.src).toBe('http://t-1.preview.localhost/')
    const openLink = screen.getByTestId('dev-server-open-new-tab') as HTMLAnchorElement
    expect(openLink.href).toBe('http://t-1.preview.localhost/')
    expect(openLink.target).toBe('_blank')
    expect(openLink.rel).toContain('noopener')
    // Stop visible, Start hidden while running.
    expect(screen.getByTestId('dev-server-stop-btn')).toBeInTheDocument()
    expect(screen.queryByTestId('dev-server-start-btn')).toBeNull()
  })

  it('renders the entrypoints bar (Model B) with a live badge on the primary', () => {
    setupHooks(makeRow({
      status: 'running', port: 30000, pid: 1234,
      preview_url: 'http://t-1.preview.localhost',
      container_host: '172.20.0.5',
      entrypoints: [
        { service: 'web', port: 5173, name: 'Web', path: '/', primary: true },
        { service: 'api', port: 8000, name: '', path: '/health', primary: false },
      ],
    }))
    render(<DevServerModePane taskId="t-1" vmId="vm-1" active />)
    const bar = screen.getByTestId('dev-server-entrypoints')
    expect(bar).toBeInTheDocument()
    expect(screen.getByTestId('dev-server-entrypoint-web').textContent).toContain('5173')
    expect(screen.getByTestId('dev-server-entrypoint-web').textContent?.toLowerCase()).toContain('live')
    expect(screen.getByTestId('dev-server-entrypoint-api').textContent).toContain('8000')
    expect(bar.textContent).toContain('172.20.0.5')
  })

  it('omits the entrypoints bar in host mode (no entrypoints)', () => {
    setupHooks(makeRow({
      status: 'running', port: 30000, pid: 1234,
      preview_url: 'http://t-1.preview.localhost',
    }))
    render(<DevServerModePane taskId="t-1" vmId="vm-1" active />)
    expect(screen.queryByTestId('dev-server-entrypoints')).toBeNull()
  })

  it('renders crashed state with error_message and restart button', () => {
    setupHooks(makeRow({
      status: 'crashed', exit_code: 1,
      error_message: 'subprocess died: ENOENT',
    }))
    render(<DevServerModePane taskId="t-1" vmId="vm-1" active />)
    const crashedEl = screen.getByTestId('dev-server-crashed-state')
    expect(crashedEl.textContent).toContain('subprocess died: ENOENT')
    // Start button labelled as restart.
    const startBtn = screen.getByTestId('dev-server-start-btn')
    expect(startBtn.textContent?.toLowerCase()).toContain('restart')
  })

  it('Start click opens dialog; Confirm fires mutate with task_id + vm_id + command', () => {
    const { startMutate } = setupHooks(makeRow())
    render(<DevServerModePane taskId="t-1" vmId="vm-1" active />)
    fireEvent.click(screen.getByTestId('dev-server-start-btn'))
    expect(screen.getByTestId('dev-server-start-dialog')).toBeInTheDocument()

    const cmdInput = screen.getByTestId('dev-server-cmd-input') as HTMLInputElement
    fireEvent.change(cmdInput, { target: { value: 'npm run dev' } })

    fireEvent.click(screen.getByTestId('dev-server-start-confirm'))
    expect(startMutate).toHaveBeenCalledWith(
      {
        task_id: 't-1', vm_id: 'vm-1',
        command: 'npm run dev', env: {},
      },
      expect.objectContaining({ onError: expect.any(Function) }),
    )
  })

  it('Start dialog parses env textarea into a record', () => {
    const { startMutate } = setupHooks(makeRow())
    render(<DevServerModePane taskId="t-1" vmId="vm-1" active />)
    fireEvent.click(screen.getByTestId('dev-server-start-btn'))

    const cmdInput = screen.getByTestId('dev-server-cmd-input') as HTMLInputElement
    fireEvent.change(cmdInput, { target: { value: 'python serve' } })

    const envInput = screen.getByTestId('dev-server-env-input') as HTMLTextAreaElement
    fireEvent.change(envInput, {
      target: { value: '# comment\nDEBUG=true\nLOG_LEVEL=info' },
    })

    fireEvent.click(screen.getByTestId('dev-server-start-confirm'))
    expect(startMutate).toHaveBeenCalledWith(
      {
        task_id: 't-1', vm_id: 'vm-1',
        command: 'python serve',
        env: { DEBUG: 'true', LOG_LEVEL: 'info' },
      },
      expect.objectContaining({ onError: expect.any(Function) }),
    )
  })

  it('Start dialog surfaces env parse error inline (does NOT fire mutate)', () => {
    const { startMutate } = setupHooks(makeRow())
    render(<DevServerModePane taskId="t-1" vmId="vm-1" active />)
    fireEvent.click(screen.getByTestId('dev-server-start-btn'))

    fireEvent.change(
      screen.getByTestId('dev-server-cmd-input'),
      { target: { value: 'npm run dev' } },
    )
    fireEvent.change(
      screen.getByTestId('dev-server-env-input'),
      { target: { value: 'malformed-line-no-equals' } },
    )
    fireEvent.click(screen.getByTestId('dev-server-start-confirm'))
    expect(screen.getByTestId('dev-server-env-error')).toBeInTheDocument()
    expect(startMutate).not.toHaveBeenCalled()
  })

  it('Stop click fires mutate immediately (no dialog)', () => {
    const { stopMutate } = setupHooks(makeRow({ status: 'running' }))
    render(<DevServerModePane taskId="t-1" vmId="vm-1" active />)
    fireEvent.click(screen.getByTestId('dev-server-stop-btn'))
    expect(stopMutate).toHaveBeenCalledWith(
      { task_id: 't-1', vm_id: 'vm-1' },
      expect.objectContaining({ onError: expect.any(Function) }),
    )
  })

  it('Start 409 surfaces via toast.info (not error) — operation in progress', async () => {
    // T10.4.followup-e: 409 from the cross-op pre-flight check is
    // informational, not a hard failure.  Distinct toast variant +
    // wording so monitoring screenshots don't read as outages.
    const axiosError = {
      message: 'Request failed with status code 409',
      response: {
        status: 409,
        data: {
          detail: 'Dev server lifecycle operation in progress for task '
            + 't-1; retry after current operation completes',
        },
      },
    }
    const startMutate = vi.fn((_vars, opts?: { onError?: (e: unknown) => void }) => {
      opts?.onError?.(axiosError)
    })
    setupHooks(makeRow(), { startMutate })
    render(<DevServerModePane taskId="t-1" vmId="vm-1" active />)
    fireEvent.click(screen.getByTestId('dev-server-start-btn'))
    fireEvent.change(
      screen.getByTestId('dev-server-cmd-input'),
      { target: { value: 'npm run dev' } },
    )
    fireEvent.click(screen.getByTestId('dev-server-start-confirm'))
    await waitFor(() => expect(mockToastInfo).toHaveBeenCalledTimes(1))
    expect(mockToastInfo).toHaveBeenCalledWith(
      'Dev server operation in progress',
      expect.objectContaining({
        description: expect.stringContaining('in progress') as string,
      }),
    )
    expect(mockToastError).not.toHaveBeenCalled()
  })

  it('Start 5xx surfaces via toast.error with backend detail', async () => {
    // Genuine server failure path remains a hard-error toast.
    const axiosError = {
      message: 'Request failed with status code 500',
      response: {
        status: 500,
        data: { detail: 'state-service unavailable' },
      },
    }
    const startMutate = vi.fn((_vars, opts?: { onError?: (e: unknown) => void }) => {
      opts?.onError?.(axiosError)
    })
    setupHooks(makeRow(), { startMutate })
    render(<DevServerModePane taskId="t-1" vmId="vm-1" active />)
    fireEvent.click(screen.getByTestId('dev-server-start-btn'))
    fireEvent.change(
      screen.getByTestId('dev-server-cmd-input'),
      { target: { value: 'npm run dev' } },
    )
    fireEvent.click(screen.getByTestId('dev-server-start-confirm'))
    await waitFor(() => expect(mockToastError).toHaveBeenCalledTimes(1))
    expect(mockToastError).toHaveBeenCalledWith(
      'Failed to start dev server',
      expect.objectContaining({ description: 'state-service unavailable' }),
    )
    expect(mockToastInfo).not.toHaveBeenCalled()
  })

  it('Stop 409 surfaces via toast.info (not error)', async () => {
    const stopMutate = vi.fn((_vars, opts?: { onError?: (e: unknown) => void }) => {
      opts?.onError?.({
        response: {
          status: 409,
          data: {
            detail: 'Cannot stop dev server for task t-1: a Start is '
              + "in flight (status='starting'); wait for it to "
              + 'complete or crash',
          },
        },
      })
    })
    setupHooks(makeRow({ status: 'running' }), { stopMutate })
    render(<DevServerModePane taskId="t-1" vmId="vm-1" active />)
    fireEvent.click(screen.getByTestId('dev-server-stop-btn'))
    await waitFor(() => expect(mockToastInfo).toHaveBeenCalledTimes(1))
    expect(mockToastInfo).toHaveBeenCalledWith(
      'Dev server operation in progress',
      expect.objectContaining({
        description: expect.stringContaining('Start is in flight') as string,
      }),
    )
    expect(mockToastError).not.toHaveBeenCalled()
  })

  it('Stop 5xx surfaces via toast.error', async () => {
    const stopMutate = vi.fn((_vars, opts?: { onError?: (e: unknown) => void }) => {
      opts?.onError?.({
        response: {
          status: 503,
          data: { detail: 'orchestrator unavailable' },
        },
      })
    })
    setupHooks(makeRow({ status: 'running' }), { stopMutate })
    render(<DevServerModePane taskId="t-1" vmId="vm-1" active />)
    fireEvent.click(screen.getByTestId('dev-server-stop-btn'))
    await waitFor(() => expect(mockToastError).toHaveBeenCalledTimes(1))
    expect(mockToastError).toHaveBeenCalledWith(
      'Failed to stop dev server',
      expect.objectContaining({ description: 'orchestrator unavailable' }),
    )
  })

  it('Stop button is HIDDEN while status=starting (T10.4.followup-e)', () => {
    // The 5s bind-verification window used to render an enabled Stop
    // button — clicking it raced against the in-flight Start activity
    // (orphan Caddy route + agent subprocess possible).  The header now
    // omits Stop entirely until the row reaches ``running`` (or
    // ``crashed`` for cleanup), matching the orchestrator pre-flight
    // gate that would FAILED_PRECONDITION the request anyway.
    setupHooks(makeRow({ status: 'starting' }))
    render(<DevServerModePane taskId="t-1" vmId="vm-1" active />)
    expect(screen.queryByTestId('dev-server-stop-btn')).toBeNull()
    expect(screen.queryByTestId('dev-server-start-btn')).toBeNull()
  })

  it('Stop button is VISIBLE for status=crashed (cleanup of leftover row)', () => {
    // T10.4.followup-e pin: ``crashed`` keeps Stop eligible because the
    // row + Caddy route may still need tear-down (the agent subprocess
    // is gone but the Council-side state lingers).
    setupHooks(makeRow({ status: 'crashed', error_message: 'oom' }))
    render(<DevServerModePane taskId="t-1" vmId="vm-1" active />)
    expect(screen.queryByTestId('dev-server-stop-btn')).not.toBeNull()
  })

  it('iframe carries key=preview_url so URL changes force a clean remount', () => {
    setupHooks(makeRow({
      status: 'running', port: 30000,
      preview_url: 'http://t-1.preview.localhost',
    }))
    const { rerender } = render(
      <DevServerModePane taskId="t-1" vmId="vm-1" active />,
    )
    const before = screen.getByTestId('dev-server-iframe')
    // Re-render with a different URL — iframe DOM element should NOT
    // be the same instance (React remount because key changed).
    setupHooks(makeRow({
      status: 'running', port: 30001,
      preview_url: 'http://t-1.preview.localhost:9999',
    }))
    rerender(<DevServerModePane taskId="t-1" vmId="vm-1" active />)
    const after = screen.getByTestId('dev-server-iframe')
    expect(after).not.toBe(before)
  })
})
