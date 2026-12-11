import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import type { DeveloperVM } from '@/types/api'
import { VmAccessDialog } from './VmAccessDialog'

// The open build shares a VM one way: the companies it is open to (RN-D21), which belong to
// whoever manages the VM. Granting a role access to it is part of a company's own roles (OC-D20),
// which the open build does not have; a paid build's section is tested with it.

vi.mock('./VmCompaniesSection', () => ({
  VmCompaniesSection: () => <div data-testid="companies-section" />,
}))

function machine(over: Partial<DeveloperVM> = {}): DeveloperVM {
  return { id: 'vm-1', name: 'laptop', may_manage: true, ...over } as DeveloperVM
}

function open(vm: DeveloperVM, canManageRoles: boolean) {
  render(<VmAccessDialog vm={vm} canManageRoles={canManageRoles} open onOpenChange={() => {}} />)
}

describe('VmAccessDialog in the open build', () => {
  it('gives the machine’s owner its companies and no role grants', () => {
    open(machine(), false)
    expect(screen.getByTestId('companies-section')).toBeInTheDocument()
    expect(screen.queryByText('Role grants')).not.toBeInTheDocument()
  })

  it('gives a Company Manager the companies and no role grants', () => {
    open(machine(), true)
    expect(screen.getByTestId('companies-section')).toBeInTheDocument()
    expect(screen.queryByText('Role grants')).not.toBeInTheDocument()
  })

  it('says who decides when there is nothing here to change', () => {
    open(machine({ may_manage: false }), true)
    expect(screen.queryByTestId('companies-section')).not.toBeInTheDocument()
    expect(screen.getByText(/whoever manages this machine/i)).toBeInTheDocument()
  })
})
