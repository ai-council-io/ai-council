import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'

const navigate = vi.fn()
vi.mock('react-router', () => ({ useNavigate: () => navigate }))
vi.mock('@/features/admin/roles/api/use-roles', () => ({
  useRoles: () => ({
    data: {
      roles: [
        { id: 'r-1', name: 'Editors', is_system: false },
        { id: 'r-2', name: 'Full Access', is_system: true },
      ],
    },
  }),
}))

import { RolesManagerDialog } from './RolesManagerDialog'

function open(canEdit: boolean) {
  render(<RolesManagerDialog companyId="co-1" companyName="Acme" canEdit={canEdit} />)
  fireEvent.click(screen.getByRole('button', { name: /roles/i }))
}

// The open build has the built-in roles only (OC-D20, OC-D23): its dialog lists the company's
// roles and opens their matrices, and offers no way to create, delete or change one — for an
// editor as for a reader. What a paid build adds is tested with it.
describe('RolesManagerDialog in the open build', () => {
  beforeEach(() => navigate.mockClear())

  it('shows an editor the roles and opens their matrices, with nothing to create or delete', () => {
    open(true)
    expect(screen.getByText('Editors')).toBeInTheDocument()
    expect(screen.queryByPlaceholderText('New role name')).toBeNull()
    expect(screen.queryByTitle('Delete role')).toBeNull()
    fireEvent.click(screen.getAllByTitle('View permissions')[0])
    expect(navigate).toHaveBeenCalledWith('/admin/roles/r-1?company_id=co-1')
    // OC-10.2: where the paid build offers "create a role", the open one says where it is.
    expect(screen.getByText(/Available in AI Council Enterprise: Custom roles\./)).toBeInTheDocument()
  })

  it('promises no change a grant would unlock', () => {
    open(false)
    expect(screen.queryByPlaceholderText('New role name')).toBeNull()
    expect(screen.queryByRole('note')).toBeNull()
    expect(screen.getAllByTitle('View permissions')).toHaveLength(2)
    expect(screen.queryByText(/AI Council Enterprise/)).toBeNull()
  })
})
