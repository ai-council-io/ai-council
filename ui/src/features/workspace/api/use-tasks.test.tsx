import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import { AxiosError, AxiosHeaders } from 'axios'
import type { AxiosResponse } from 'axios'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

// Tests for `useTaskPush` (T8.3.5.b.1) — focused on the 412 detail
// extraction path that's hard to exercise from a component test.
// Other mutations in `use-tasks.ts` (commit, suggest, abandon, ...)
// are covered indirectly through their consumer components'
// integration suites.

// vi.mock must be hoisted above imports that would otherwise pull
// the real module — the apiClient mock has to land before
// `use-tasks.ts` resolves its import.
const { mockedPost } = vi.hoisted(() => ({
  mockedPost: vi.fn(),
}))

vi.mock('@/lib/api-client', () => ({
  apiClient: {
    post: mockedPost,
  },
}))

import {
  PushPolicyViolationError,
  SmellDeltaViolationError,
  useTaskPush,
} from './use-tasks'


function buildAxiosError(
  status: number,
  data: unknown,
): AxiosError {
  // Realistic axios shape — interceptor-rejected response carries
  // the error config + response objects, and `axios.isAxiosError`
  // discriminates on the marker (we use the AxiosError class itself
  // here so the discriminator returns true).
  const response: AxiosResponse = {
    data,
    status,
    statusText: status === 412 ? 'Precondition Failed' : 'Error',
    headers: new AxiosHeaders(),
    config: { headers: new AxiosHeaders() },
  }
  const err = new AxiosError(
    'Request failed',
    String(status),
    response.config,
    null,
    response,
  )
  return err
}


function makeWrapper() {
  const qc = new QueryClient({
    defaultOptions: {
      mutations: { retry: false },
      queries: { retry: false },
    },
  })
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  }
}


describe('useTaskPush', () => {
  beforeEach(() => {
    mockedPost.mockReset()
  })
  afterEach(() => {
    mockedPost.mockReset()
  })

  it('returns the push response on 200', async () => {
    mockedPost.mockResolvedValue({
      data: {
        pushed_sha: '0123456789abcdef0123456789abcdef01234567',
        remote_ref: 'refs/heads/main',
      },
    })
    const { result } = renderHook(() => useTaskPush(), {
      wrapper: makeWrapper(),
    })

    await act(async () => {
      result.current.mutate({
        task_id: 'task-1',
        body: { branch: 'main' },
      })
    })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(result.current.data).toEqual({
      pushed_sha: '0123456789abcdef0123456789abcdef01234567',
      remote_ref: 'refs/heads/main',
    })
  })

  it('threads the request body verbatim into the POST', async () => {
    mockedPost.mockResolvedValue({
      data: { pushed_sha: 'a'.repeat(40), remote_ref: 'refs/heads/main' },
    })
    const { result } = renderHook(() => useTaskPush(), {
      wrapper: makeWrapper(),
    })

    await act(async () => {
      result.current.mutate({
        task_id: 'task-7',
        body: {
          branch: 'feat-foo',
          force_push: true,
          confirmed_reasons: ['protected_branch', 'requires_approvals'],
        },
      })
    })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(mockedPost).toHaveBeenCalledWith(
      '/tasks/task-7/push',
      {
        branch: 'feat-foo',
        force_push: true,
        confirmed_reasons: ['protected_branch', 'requires_approvals'],
      },
    )
  })

  it('throws PushPolicyViolationError on 412 with policy_blocked detail', async () => {
    mockedPost.mockRejectedValue(
      buildAxiosError(412, {
        detail: {
          type: 'policy_blocked',
          reasons: ['force_push_disallowed', 'force_push_user_restricted'],
          message: 'push blocked by policy: reasons=force_push_disallowed,force_push_user_restricted',
        },
      }),
    )
    const { result } = renderHook(() => useTaskPush(), {
      wrapper: makeWrapper(),
    })

    await act(async () => {
      result.current.mutate({
        task_id: 'task-1',
        body: { branch: 'main', force_push: true },
      })
    })

    await waitFor(() => expect(result.current.isError).toBe(true))
    expect(result.current.error).toBeInstanceOf(PushPolicyViolationError)
    const policyErr = result.current.error as PushPolicyViolationError
    expect(policyErr.detail.type).toBe('policy_blocked')
    expect(policyErr.detail.reasons).toEqual([
      'force_push_disallowed',
      'force_push_user_restricted',
    ])
  })

  it('throws PushPolicyViolationError on 412 with confirmations_missing detail', async () => {
    mockedPost.mockRejectedValue(
      buildAxiosError(412, {
        detail: {
          type: 'confirmations_missing',
          reasons: ['protected_branch'],
          message: 'push requires confirmations: reasons=protected_branch',
        },
      }),
    )
    const { result } = renderHook(() => useTaskPush(), {
      wrapper: makeWrapper(),
    })

    await act(async () => {
      result.current.mutate({
        task_id: 'task-1',
        body: { branch: 'main' },
      })
    })

    await waitFor(() => expect(result.current.isError).toBe(true))
    expect(result.current.error).toBeInstanceOf(PushPolicyViolationError)
    const policyErr = result.current.error as PushPolicyViolationError
    expect(policyErr.detail.type).toBe('confirmations_missing')
    expect(policyErr.detail.reasons).toEqual(['protected_branch'])
  })

  it('passes through non-412 errors as plain Error', async () => {
    // 503 — service unavailable.  Not a policy violation; UI handles
    // it as a generic "transient failure, click retry" toast.
    mockedPost.mockRejectedValue(
      buildAxiosError(503, { detail: 'forge unreachable' }),
    )
    const { result } = renderHook(() => useTaskPush(), {
      wrapper: makeWrapper(),
    })

    await act(async () => {
      result.current.mutate({
        task_id: 'task-1',
        body: { branch: 'main' },
      })
    })

    await waitFor(() => expect(result.current.isError).toBe(true))
    expect(result.current.error).not.toBeInstanceOf(PushPolicyViolationError)
  })

  it('throws SmellDeltaViolationError on 412 with smell_delta_violation detail', async () => {
    mockedPost.mockRejectedValue(
      buildAxiosError(412, {
        detail: {
          type: 'smell_delta_violation',
          violations: [
            {
              smell_type: 'god_class',
              severity: 'critical',
              description: 'too big',
              file_path: 'src/foo.py',
              entity_fqn: 'proj::module/src.foo',
            },
          ],
          message: 'push blocked by critical smells: ...',
        },
      }),
    )
    const { result } = renderHook(() => useTaskPush(), {
      wrapper: makeWrapper(),
    })

    await act(async () => {
      result.current.mutate({
        task_id: 'task-1',
        body: { branch: 'main' },
      })
    })

    await waitFor(() => expect(result.current.isError).toBe(true))
    expect(result.current.error).toBeInstanceOf(SmellDeltaViolationError)
    expect(result.current.error).not.toBeInstanceOf(PushPolicyViolationError)
    const smellErr = result.current.error as SmellDeltaViolationError
    expect(smellErr.detail.type).toBe('smell_delta_violation')
    expect(smellErr.detail.violations).toHaveLength(1)
    expect(smellErr.detail.violations[0].smell_type).toBe('god_class')
    expect(smellErr.detail.violations[0].file_path).toBe('src/foo.py')
  })

  it('passes through 412 with malformed detail as plain Error', async () => {
    // api-gateway's defensive fallback: when rag-service ships a
    // FAILED_PRECONDITION message that doesn't match the wire
    // format, the gateway returns 412 with `detail` as a raw
    // string.  The hook's type-guard rejects this and lets the
    // plain AxiosError propagate — UI surfaces the raw text.
    mockedPost.mockRejectedValue(
      buildAxiosError(412, { detail: 'some unstructured message' }),
    )
    const { result } = renderHook(() => useTaskPush(), {
      wrapper: makeWrapper(),
    })

    await act(async () => {
      result.current.mutate({
        task_id: 'task-1',
        body: { branch: 'main' },
      })
    })

    await waitFor(() => expect(result.current.isError).toBe(true))
    expect(result.current.error).not.toBeInstanceOf(PushPolicyViolationError)
  })
})
