import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'

import type { HookMachine } from '@/features/machines/api/use-machines'

let listing: { data?: { machines: HookMachine[] }; isLoading: boolean; isError: boolean }
const remove = vi.fn()

vi.mock('@/features/machines/api/use-machines', () => ({
  useMyMachines: () => listing,
  useRemoveMachine: () => ({ mutate: remove, isPending: false, variables: undefined }),
  useServedHooksVersion: () => ({ data: undefined }),
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

import { MyComputersSection } from './MyComputersSection'

const NIXOS: HookMachine = {
  machine_id: '6f1c2b9e-1111-4a2b-9c3d-000000000002', platform: 'Linux riscv64', os_name: 'NixOS 24.05',
  program: 'unavailable: there is no build for this platform (Linux riscv64)',
  self_update: '', problems: ['the hook program cannot run on this machine.'], agents: [],
  council_version: '', built_at: '', working_copy: '', program_stale: false, fully_working: false, owner_id: 'me', owner_name: 'Ivan', owner_email: 'ivan@example.test',
  first_seen_at: null, reported_at: '2026-11-18T08:00:00Z', silent: false, silent_after_hours: 72,
}

beforeEach(() => {
  listing = { data: { machines: [] }, isLoading: false, isError: false }
  remove.mockReset()
})

describe('MyComputersSection (HK-D11)', () => {
  it('shows ones own computers and removes one on request', () => {
    listing = { data: { machines: [NIXOS] }, isLoading: false, isError: false }
    render(<MyComputersSection canManage />)
    const row = screen.getByTestId('machine-row')
    expect(row).toHaveTextContent('the hook program cannot run on this machine.')
    fireEvent.click(within(row).getByRole('button', { name: /remove/i }))
    expect(remove).toHaveBeenCalledWith(NIXOS.machine_id, expect.anything())
  })

  it('without Profile · Edit there is nothing to remove with', () => {
    listing = { data: { machines: [NIXOS] }, isLoading: false, isError: false }
    render(<MyComputersSection canManage={false} />)
    expect(within(screen.getByTestId('machine-row')).queryByRole('button', { name: /remove/i })).not.toBeInTheDocument()
  })

  it('a listing that could not be read says so rather than showing no computers', () => {
    listing = { data: undefined, isLoading: false, isError: true }
    render(<MyComputersSection canManage />)
    expect(screen.getByText(/could not be read/i)).toBeInTheDocument()
    expect(screen.queryByTestId('machines-empty')).not.toBeInTheDocument()
  })
})
