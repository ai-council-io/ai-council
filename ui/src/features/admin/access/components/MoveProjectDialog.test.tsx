import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, within } from '@testing-library/react'

interface Member { user_id: string; email: string; name: string; status: string }

const targetMembers: { members: Member[] } = { members: [] }
const isAdmin = { value: true }

const moveMutate = vi.fn(
  (
    _vars: unknown,
    opts?: { onSuccess?: () => void; onError?: (e: Error) => void },
  ) => {
    opts?.onSuccess?.()
  },
)

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
}))
vi.mock('@/features/auth/hooks/use-permissions', () => ({
  usePermissions: () => ({ isPlatformAdmin: isAdmin.value, userId: 'me' }),
}))
vi.mock('@/features/admin/companies/api/use-admin-companies', () => ({
  useAdminCompanies: () => ({
    data: {
      companies: [
        { id: 'src-co', name: 'Source', status: 'active' },
        { id: 'tgt-co', name: 'Target', status: 'active' },
        { id: 'dead-co', name: 'Dead', status: 'deleted' },
      ],
    },
  }),
}))
vi.mock('@/features/companies/api/use-companies', () => ({
  useCompanies: () => ({
    data: {
      companies: [
        { id: 'src-co', name: 'Source', is_company_manager: true },
        { id: 'tgt-co', name: 'Target', is_company_manager: true },
        { id: 'other-co', name: 'Other', is_company_manager: false },
      ],
    },
  }),
}))
vi.mock('@/features/companies/api/use-company-members', () => ({
  useCompanyMembers: () => ({ data: { members: targetMembers.members } }),
}))
vi.mock('../api/use-move-project', () => ({
  useMoveProject: () => ({ mutate: moveMutate, isPending: false }),
}))

import { MoveProjectDialog } from './MoveProjectDialog'
import { toast } from 'sonner'

function open(props?: Partial<Parameters<typeof MoveProjectDialog>[0]>) {
  render(
    <MoveProjectDialog
      sourceCompanyId="src-co"
      projectId="p-1"
      projectName="demo"
      currentOwnerId="owner-1"
      currentOwnerLabel="owner@example.com"
      {...props}
    />,
  )
  fireEvent.click(screen.getByRole('button', { name: /move/i }))
  return screen.getByRole('dialog')
}

beforeEach(() => {
  targetMembers.members = []
  isAdmin.value = true
  moveMutate.mockClear()
  vi.mocked(toast.success).mockClear()
})

describe('MoveProjectDialog', () => {
  it('excludes the source and deleted companies from the target picker (admin)', () => {
    const dialog = open()
    const select = within(dialog).getByLabelText('Target company') as HTMLSelectElement
    const values = Array.from(select.options).map((o) => o.value)
    expect(values).toContain('tgt-co')
    expect(values).not.toContain('src-co')
    expect(values).not.toContain('dead-co')
  })

  it('offers only managed companies for a non-admin manager', () => {
    isAdmin.value = false
    const dialog = open()
    const select = within(dialog).getByLabelText('Target company') as HTMLSelectElement
    const values = Array.from(select.options).map((o) => o.value)
    expect(values).toContain('tgt-co')
    expect(values).not.toContain('other-co') // not a manager there
    expect(values).not.toContain('src-co')
  })

  it('moves in one step when the current owner is already a target member', () => {
    targetMembers.members = [
      { user_id: 'owner-1', email: 'owner@example.com', name: 'O', status: 'active' },
    ]
    const dialog = open()
    fireEvent.change(within(dialog).getByLabelText('Target company'), {
      target: { value: 'tgt-co' },
    })
    // No ownership picker — a confirmation line instead.
    expect(within(dialog).getByText(/stays the owner/i)).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Move project' }))
    expect(moveMutate).toHaveBeenCalledTimes(1)
    expect(moveMutate.mock.calls[0][0]).toMatchObject({
      projectId: 'p-1',
      targetCompanyId: 'tgt-co',
      newOwnerId: '',
      addOwnerToTarget: false,
    })
  })

  it('blocks submit until ownership is resolved when owner is not in target', () => {
    targetMembers.members = [
      { user_id: 'u-2', email: 'bob@example.com', name: 'Bob', status: 'active' },
    ]
    const dialog = open()
    fireEvent.change(within(dialog).getByLabelText('Target company'), {
      target: { value: 'tgt-co' },
    })
    // 'keep' (add current owner) is the default and is a valid resolution.
    expect(
      within(dialog).getByRole('button', { name: 'Move project' }),
    ).toBeEnabled()
    // Switching to 'new' without picking a member disables submit again.
    fireEvent.click(within(dialog).getByRole('radio', { name: /hand ownership/i }))
    expect(
      within(dialog).getByRole('button', { name: 'Move project' }),
    ).toBeDisabled()
  })

  it('adds the current owner to the target when that option is chosen', () => {
    targetMembers.members = [
      { user_id: 'u-2', email: 'bob@example.com', name: 'Bob', status: 'active' },
    ]
    const dialog = open()
    fireEvent.change(within(dialog).getByLabelText('Target company'), {
      target: { value: 'tgt-co' },
    })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Move project' }))
    expect(moveMutate.mock.calls[0][0]).toMatchObject({
      targetCompanyId: 'tgt-co',
      newOwnerId: '',
      addOwnerToTarget: true,
    })
  })

  it('hands ownership to a picked target member', () => {
    targetMembers.members = [
      { user_id: 'u-2', email: 'bob@example.com', name: 'Bob', status: 'active' },
    ]
    const dialog = open()
    fireEvent.change(within(dialog).getByLabelText('Target company'), {
      target: { value: 'tgt-co' },
    })
    fireEvent.click(within(dialog).getByRole('radio', { name: /hand ownership/i }))
    fireEvent.change(within(dialog).getByLabelText('New owner'), {
      target: { value: 'u-2' },
    })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Move project' }))
    expect(moveMutate.mock.calls[0][0]).toMatchObject({
      newOwnerId: 'u-2',
      addOwnerToTarget: false,
    })
  })

  it('forces picking a new owner for an ownerless project', () => {
    targetMembers.members = [
      { user_id: 'u-2', email: 'bob@example.com', name: 'Bob', status: 'active' },
    ]
    const dialog = open({ currentOwnerId: '', currentOwnerLabel: '' })
    fireEvent.change(within(dialog).getByLabelText('Target company'), {
      target: { value: 'tgt-co' },
    })
    // No "keep current owner" radio for an ownerless project.
    expect(within(dialog).queryByRole('radio', { name: /current owner/i })).toBeNull()
    // Submit blocked until a new owner is chosen.
    expect(
      within(dialog).getByRole('button', { name: 'Move project' }),
    ).toBeDisabled()
    fireEvent.change(within(dialog).getByLabelText('New owner'), {
      target: { value: 'u-2' },
    })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Move project' }))
    expect(moveMutate.mock.calls[0][0]).toMatchObject({ newOwnerId: 'u-2' })
  })
})
