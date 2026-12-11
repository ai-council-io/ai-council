import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

// vi.mock must hoist above the import of `use-vms.ts`.
const { mockedGet, mockedPost, mockedDelete } = vi.hoisted(() => ({
  mockedGet: vi.fn(),
  mockedPost: vi.fn(),
  mockedDelete: vi.fn(),
}))

vi.mock('@/lib/api-client', () => ({
  apiClient: { get: mockedGet, post: mockedPost, delete: mockedDelete },
}))

import { __clearToolkitWatches, useDeleteVM, useUpdateToolkit, useVMs } from './use-vms'
import type { DeveloperVM, ListVMsResponse } from '@/types/api'


function vm(overrides: Partial<DeveloperVM> = {}): DeveloperVM {
  return {
    id: 'vm-1',
    user_id: 'u',
    name: 'laptop',
    enrollment_status: 'online',
    first_connected_at: 0,
    last_seen_at: 0,
    revoked_at: 0,
    metadata: {},
    created_at: 0,
    vm_host: '',
    installed_bundle_id: 'b1',
    agent_version: '',
    update_status: '',
    update_error: '',
    toolkit_updated_at: 0,
    requested_bundle_id: '',
    latest_bundle_id: 'b2',
    latest_display_version: 'v2 (b2)',
    // Host resources; resources_at: 0 = never reported, which is distinct from
    // a VM that measured zeros.
    cpu_pct: 0,
    mem_used_bytes: 0,
    mem_total_bytes: 0,
    disk_used_bytes: 0,
    disk_total_bytes: 0,
    resources_at: 0,
    // ADR-120: every `GET /vms` row says whether the caller may act on it.
    may_manage: true,
    // RN-D21: and whether they may run a task on it, and which companies it is open to.
    may_run_tasks: true,
    shared_company_ids: [],
    placement: 'vm',
    ...overrides,
  }
}

function list(vms: DeveloperVM[]): ListVMsResponse {
  return { vms }
}

const VMS_QUERY_KEY = ['settings', 'developer-vms'] as const

/** Render `useVMs` + `useUpdateToolkit` against one shared QueryClient so the
 *  optimistic write and the pending-watch set are visible to both.  The client
 *  is returned so settled-state assertions can read the cache directly —
 *  immune to React Query's notify-flush lag under fake timers. */
function renderVMsWithUpdate() {
  const client = new QueryClient({
    defaultOptions: {
      // gcTime stays at its default (the app doesn't override it) — gcTime:0
      // would evict the active list query between renders and is unrealistic.
      queries: { retry: false },
      mutations: { retry: false },
    },
  })
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
  const rendered = renderHook(
    () => ({ vms: useVMs(), update: useUpdateToolkit() }),
    { wrapper },
  )
  const cachedVM = () =>
    client.getQueryData<ListVMsResponse>([...VMS_QUERY_KEY])?.vms[0]
  return { ...rendered, client, cachedVM }
}


describe('useUpdateToolkit (T-VMU optimistic + pending-watch polling)', () => {
  beforeEach(() => {
    mockedGet.mockReset()
    mockedPost.mockReset()
    __clearToolkitWatches()
  })

  afterEach(() => {
    vi.useRealTimers()
    __clearToolkitWatches()
  })

  it('optimistically flips the clicked VM to `updating` immediately', async () => {
    mockedGet.mockResolvedValue({ data: list([vm({ update_status: '' })]) })
    mockedPost.mockResolvedValue({
      data: { scheduled: true, workflow_id: 'wf', current_bundle_id: 'b1' },
    })

    const { result, cachedVM } = renderVMsWithUpdate()
    await waitFor(() => expect(result.current.vms.isSuccess).toBe(true))
    expect(result.current.vms.data?.vms[0].update_status).toBe('')

    await act(async () => {
      await result.current.update.mutateAsync({ vm_id: 'vm-1' })
    })

    expect(mockedPost).toHaveBeenCalledWith('/vms/vm-1/toolkit/update')
    // The row reads `updating` before any server confirmation — the server in
    // this test never says `updating` at all. Asserted first on the CACHE, which
    // the optimistic write sets synchronously; the rendered value follows on
    // React Query's notify flush, whose timing belongs to its scheduler, and a
    // bare read of `result.current` right after the mutation lost that race once
    // in a loaded full-suite run (2026-09-21).
    expect(cachedVM()?.update_status).toBe('updating')
    await waitFor(() => expect(result.current.vms.data?.vms[0].update_status).toBe('updating'))
  })

  it('keeps polling through the orchestrator-write race, then stops once the target bundle is reached', async () => {
    // `server` simulates the orchestrator-driven row; the test advances it
    // between polls. The race is poll#1 still reading the pre-update status.
    let server = vm({ update_status: '' })
    mockedGet.mockImplementation(async () => ({ data: list([{ ...server }]) }))
    mockedPost.mockResolvedValue({
      data: { scheduled: true, workflow_id: 'wf', current_bundle_id: 'b1' },
    })

    const { result, cachedVM } = renderVMsWithUpdate()
    await waitFor(() => expect(result.current.vms.isSuccess).toBe(true))
    const callsBeforeKick = mockedGet.mock.calls.length // 1

    vi.useFakeTimers()
    await act(async () => {
      await result.current.update.mutateAsync({ vm_id: 'vm-1' })
    })
    // Flush React Query's notify (Vitest fakes queueMicrotask) so the
    // optimistic write is observable.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(result.current.vms.data?.vms[0].update_status).toBe('updating')

    // poll#1 — orchestrator hasn't persisted `updating` yet (the race).
    // The row must stay `updating` (no flicker back to available).
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5_000)
    })
    expect(cachedVM()?.update_status).toBe('updating')

    // poll#2 — orchestrator now reports `updating`.
    server = vm({ update_status: 'updating' })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5_000)
    })
    expect(cachedVM()?.update_status).toBe('updating')

    // poll#3 — agent reconnected on the new bundle; target reached.
    server = vm({ update_status: 'succeeded', installed_bundle_id: 'b2' })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5_000)
    })
    // Read the cache directly: it settles synchronously when the fetch
    // resolves, unlike `result.current` whose re-render is batched a tick late
    // under fake timers.
    expect(cachedVM()?.update_status).toBe('succeeded')
    expect(cachedVM()?.installed_bundle_id).toBe('b2')

    // It actually kept polling past the racy poll#1 (proves the fix).
    const callsAfterTarget = mockedGet.mock.calls.length
    expect(callsAfterTarget).toBeGreaterThanOrEqual(callsBeforeKick + 3)

    // Target reached → pending cleared → polling stops (no further GETs).
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20_000)
    })
    expect(mockedGet.mock.calls.length).toBe(callsAfterTarget)
  })

  it('shows a refusal that lands before any poll saw `updating`', async () => {
    // The VM refuses a runtime whose sha256 does not match within a second and its
    // agent reports at once — the row goes updating → failed between two polls.
    // The failure carries a toolkit_updated_at stamped after the click, so it is
    // this update's verdict, not a stale prior one (live multipass run, 2026-10-31).
    let server = vm({ update_status: 'failed', update_error: 'old cause', toolkit_updated_at: 100 })
    mockedGet.mockImplementation(async () => ({ data: list([{ ...server }]) }))
    mockedPost.mockResolvedValue({
      data: { scheduled: true, workflow_id: 'wf', current_bundle_id: 'b1' },
    })

    const { result, cachedVM } = renderVMsWithUpdate()
    await waitFor(() => expect(result.current.vms.isSuccess).toBe(true))

    vi.useFakeTimers()
    await act(async () => {
      await result.current.update.mutateAsync({ vm_id: 'vm-1' })
    })
    server = vm({
      update_status: 'failed',
      update_error: 'the agent runtime could not be downloaded from Council or failed its sha256 check',
      toolkit_updated_at: 160,
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5_000)
    })

    expect(cachedVM()?.update_status).toBe('failed')
    expect(cachedVM()?.update_error).toContain('sha256')
    const calls = mockedGet.mock.calls.length
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20_000)
    })
    expect(mockedGet.mock.calls.length).toBe(calls)
  })

  it('does not take the previous attempt\'s failure for this one', async () => {
    // Before the orchestrator flips the row to `updating`, a poll still reads the
    // failure the LAST attempt left — same toolkit_updated_at as at the click.
    let server = vm({ update_status: 'failed', update_error: 'old cause', toolkit_updated_at: 100 })
    mockedGet.mockImplementation(async () => ({ data: list([{ ...server }]) }))
    mockedPost.mockResolvedValue({
      data: { scheduled: true, workflow_id: 'wf', current_bundle_id: 'b1' },
    })

    const { result, cachedVM } = renderVMsWithUpdate()
    await waitFor(() => expect(result.current.vms.isSuccess).toBe(true))

    vi.useFakeTimers()
    await act(async () => {
      await result.current.update.mutateAsync({ vm_id: 'vm-1' })
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5_000)
    })
    expect(cachedVM()?.update_status).toBe('updating')

    server = vm({ update_status: 'updating', toolkit_updated_at: 100 })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5_000)
    })
    server = vm({ update_status: 'succeeded', installed_bundle_id: 'b2', toolkit_updated_at: 170 })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5_000)
    })
    expect(cachedVM()?.update_status).toBe('succeeded')
  })

  it('rolls back the optimistic flip and stops watching when the POST fails (409 in-flight)', async () => {
    mockedGet.mockResolvedValue({ data: list([vm({ update_status: '' })]) })
    mockedPost.mockRejectedValue({ response: { status: 409 } })

    const { result } = renderVMsWithUpdate()
    await waitFor(() => expect(result.current.vms.isSuccess).toBe(true))

    vi.useFakeTimers()
    await act(async () => {
      await result.current.update
        .mutateAsync({ vm_id: 'vm-1' })
        .catch(() => undefined)
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })

    // Optimistic `updating` is rolled back to the pre-click status.
    expect(result.current.vms.data?.vms[0].update_status).toBe('')

    // No pending watch survives a failed kick → no polling is armed.
    const callsAfterError = mockedGet.mock.calls.length
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20_000)
    })
    expect(mockedGet.mock.calls.length).toBe(callsAfterError)
  })
})


describe('useDeleteVM (T-VM-purge — permanent removal)', () => {
  beforeEach(() => {
    mockedDelete.mockReset()
  })

  function renderDelete() {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    })
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    )
    return renderHook(() => useDeleteVM(), { wrapper })
  }

  it('DELETEs the VM with the purge=true query flag', async () => {
    mockedDelete.mockResolvedValue({ data: undefined })
    const { result } = renderDelete()

    await act(async () => {
      await result.current.mutateAsync({ vm_id: 'vm-1' })
    })

    expect(mockedDelete).toHaveBeenCalledWith('/vms/vm-1?purge=true')
  })

  it('URL-encodes the vm id', async () => {
    mockedDelete.mockResolvedValue({ data: undefined })
    const { result } = renderDelete()

    await act(async () => {
      await result.current.mutateAsync({ vm_id: 'vm/odd id' })
    })

    expect(mockedDelete).toHaveBeenCalledWith('/vms/vm%2Fodd%20id?purge=true')
  })
})
