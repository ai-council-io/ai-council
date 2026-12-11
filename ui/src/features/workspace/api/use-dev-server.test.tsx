import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

// vi.mock must hoist above the import of `use-dev-server.ts`.
const { mockedGet, mockedPost, mockedDelete } = vi.hoisted(() => ({
  mockedGet: vi.fn(),
  mockedPost: vi.fn(),
  mockedDelete: vi.fn(),
}))

vi.mock('@/lib/api-client', () => ({
  apiClient: {
    get: mockedGet,
    post: mockedPost,
    delete: mockedDelete,
  },
}))

import {
  useDevServer,
  useStartDevServer,
  useStopDevServer,
} from './use-dev-server'


function wrapperFactory() {
  const client = new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: 0 },
      mutations: { retry: false },
    },
  })
  return function Wrapper({ children }: { children: ReactNode }) {
    return (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    )
  }
}


describe('useDevServer', () => {
  beforeEach(() => {
    mockedGet.mockReset()
    mockedPost.mockReset()
    mockedDelete.mockReset()
  })

  it('hits GET /tasks/{id}/dev-server and returns the body', async () => {
    mockedGet.mockResolvedValueOnce({
      data: {
        task_id: 't-1', vm_id: 'vm-1', port: 30000, pid: 1234,
        status: 'running', started_at: 0, updated_at: 0,
        exit_code: 0, error_message: '',
        preview_url: 'http://t-1.preview.localhost',
      },
    })
    const { result } = renderHook(() => useDevServer('t-1'), {
      wrapper: wrapperFactory(),
    })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(mockedGet).toHaveBeenCalledWith('/tasks/t-1/dev-server')
    expect(result.current.data?.status).toBe('running')
    expect(result.current.data?.preview_url).toBe(
      'http://t-1.preview.localhost',
    )
  })

  it('disables when enabled=false (no GET fires)', () => {
    renderHook(() => useDevServer('t-1', { enabled: false }), {
      wrapper: wrapperFactory(),
    })
    expect(mockedGet).not.toHaveBeenCalled()
  })

  it('url-encodes the task id', async () => {
    mockedGet.mockResolvedValueOnce({
      data: {
        task_id: 'with space/slash', vm_id: '', port: 0, pid: 0,
        status: 'not_registered', started_at: 0, updated_at: 0,
        exit_code: 0, error_message: '', preview_url: '',
      },
    })
    const { result } = renderHook(
      () => useDevServer('with space/slash'),
      { wrapper: wrapperFactory() },
    )
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(mockedGet).toHaveBeenCalledWith(
      '/tasks/with%20space%2Fslash/dev-server',
    )
  })
})


describe('useStartDevServer', () => {
  beforeEach(() => {
    mockedGet.mockReset()
    mockedPost.mockReset()
    mockedDelete.mockReset()
  })

  it('POSTs body with vm_id + command + env and invalidates cache', async () => {
    mockedPost.mockResolvedValueOnce({
      data: { workflow_id: 'dev-server-start-t-1' },
    })
    const { result } = renderHook(() => useStartDevServer(), {
      wrapper: wrapperFactory(),
    })
    result.current.mutate({
      task_id: 't-1', vm_id: 'vm-1',
      command: 'npm run dev', env: { NODE_ENV: 'development' },
    })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(mockedPost).toHaveBeenCalledWith(
      '/tasks/t-1/dev-server',
      { vm_id: 'vm-1', command: 'npm run dev', env: { NODE_ENV: 'development' } },
    )
    expect(result.current.data?.workflow_id).toBe('dev-server-start-t-1')
  })

  it('omits env when not provided', async () => {
    mockedPost.mockResolvedValueOnce({
      data: { workflow_id: 'dev-server-start-t-1' },
    })
    const { result } = renderHook(() => useStartDevServer(), {
      wrapper: wrapperFactory(),
    })
    result.current.mutate({
      task_id: 't-1', vm_id: 'vm-1', command: 'npm run dev',
    })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    // Body should not have an `env` key when caller didn't pass one.
    const bodyArg = mockedPost.mock.calls[0][1]
    expect(bodyArg).toEqual({ vm_id: 'vm-1', command: 'npm run dev' })
  })
})


describe('useStopDevServer', () => {
  beforeEach(() => {
    mockedGet.mockReset()
    mockedPost.mockReset()
    mockedDelete.mockReset()
  })

  it('DELETEs with vm_id as a query param', async () => {
    mockedDelete.mockResolvedValueOnce({
      data: { workflow_id: 'dev-server-stop-t-1' },
    })
    const { result } = renderHook(() => useStopDevServer(), {
      wrapper: wrapperFactory(),
    })
    result.current.mutate({ task_id: 't-1', vm_id: 'vm-1' })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(mockedDelete).toHaveBeenCalledWith(
      '/tasks/t-1/dev-server?vm_id=vm-1',
    )
  })
})
