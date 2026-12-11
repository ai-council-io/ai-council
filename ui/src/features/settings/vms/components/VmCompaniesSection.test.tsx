import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { AxiosError, AxiosHeaders } from 'axios'
import type { DeveloperVM } from '@/types/api'
import type { CompanyView } from '@/features/companies/api/use-companies'
import { VmCompaniesSection } from './VmCompaniesSection'

// RN-D21: a machine is open to a set of companies, whose members run tasks on it without a
// grant. A platform admin chooses among every company; anyone else who manages the machine among
// the companies they belong to — the server keeps the rest of the set as it was.

const mutateAsync = vi.fn()
vi.mock('../api/use-vms', () => ({
  useSetVMCompanies: () => ({ mutateAsync, isPending: false }),
}))

let companies: CompanyView[] = []
vi.mock('@/features/companies/api/use-companies', () => ({
  useCompanies: () => ({ data: { companies, active_company_id: companies[0]?.id ?? '' } }),
}))

let isPlatformAdmin = false
vi.mock('@/features/auth/hooks/use-permissions', () => ({
  usePermissions: () => ({ isPlatformAdmin }),
}))

const toastSuccess = vi.fn()
vi.mock('sonner', () => ({ toast: { success: (m: string) => toastSuccess(m), error: vi.fn() } }))

function company(id: string, name: string, member_status = 'active'): CompanyView {
  return { id, name, slug: id, is_company_manager: false, member_status }
}

function machine(over: Partial<DeveloperVM> = {}): DeveloperVM {
  return {
    id: 'vm-1',
    name: 'council server',
    placement: 'council_host',
    shared_company_ids: ['co-default'],
    may_manage: true,
    may_run_tasks: true,
    ...over,
  } as DeveloperVM
}

function refusal(detail: string): AxiosError {
  return new AxiosError('Request failed with status code 403', '403', undefined, undefined, {
    data: { detail },
    status: 403,
    statusText: 'Forbidden',
    headers: {},
    config: { headers: new AxiosHeaders() },
  })
}

beforeEach(() => {
  mutateAsync.mockReset()
  toastSuccess.mockReset()
  isPlatformAdmin = false
  companies = []
})

describe('VmCompaniesSection', () => {
  it('lets a platform admin open the machine to any company', async () => {
    isPlatformAdmin = true
    companies = [company('co-default', 'Default Company'), company('co-acme', 'Acme Corp')]
    mutateAsync.mockResolvedValue(machine({ shared_company_ids: ['co-acme', 'co-default'] }))
    render(<VmCompaniesSection vm={machine()} />)

    expect(screen.getByRole('checkbox', { name: 'Default Company' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: 'Acme Corp' })).not.toBeChecked()
    const save = screen.getByRole('button', { name: 'Save companies' })
    expect(save).toBeDisabled()

    fireEvent.click(screen.getByRole('checkbox', { name: 'Acme Corp' }))
    fireEvent.click(save)

    await waitFor(() => expect(mutateAsync).toHaveBeenCalledTimes(1))
    const sent = mutateAsync.mock.calls[0][0]
    expect(sent.vm_id).toBe('vm-1')
    expect([...sent.company_ids].sort()).toEqual(['co-acme', 'co-default'])
    await waitFor(() => expect(toastSuccess).toHaveBeenCalledWith('Companies saved'))
    expect(save).toBeDisabled()
  })

  it('offers someone else only their own companies and counts the rest it keeps', async () => {
    companies = [
      company('co-mine', 'My Team'),
      // A suspended membership is no membership to open a machine to.
      company('co-paused', 'Paused Team', 'suspended'),
    ]
    mutateAsync.mockResolvedValue(machine({ shared_company_ids: ['co-x', 'co-y'] }))
    render(<VmCompaniesSection vm={machine({ shared_company_ids: ['co-mine', 'co-x', 'co-y'] })} />)

    expect(screen.getByRole('checkbox', { name: 'My Team' })).toBeChecked()
    expect(screen.queryByRole('checkbox', { name: 'Paused Team' })).not.toBeInTheDocument()
    expect(screen.getByText(/also open to 2 other companies/i)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('checkbox', { name: 'My Team' }))
    fireEvent.click(screen.getByRole('button', { name: 'Save companies' }))

    // Only the caller's own companies travel; the server keeps co-x and co-y.
    await waitFor(() => expect(mutateAsync).toHaveBeenCalledWith({ vm_id: 'vm-1', company_ids: [] }))
  })

  it('says the local agent does not keep one company’s tasks from another', () => {
    isPlatformAdmin = true
    companies = [company('co-default', 'Default Company')]
    render(<VmCompaniesSection vm={machine()} />)
    expect(screen.getByText(/tasks on this machine are not isolated/i)).toBeInTheDocument()
  })

  it('says nothing about isolation on a developer machine', () => {
    isPlatformAdmin = true
    companies = [company('co-default', 'Default Company')]
    render(<VmCompaniesSection vm={machine({ placement: 'vm', shared_company_ids: [] })} />)
    expect(screen.queryByText(/not isolated/i)).not.toBeInTheDocument()
  })

  it('keeps the choice and names the server’s reason when saving fails', async () => {
    isPlatformAdmin = true
    companies = [company('co-default', 'Default Company'), company('co-acme', 'Acme Corp')]
    mutateAsync.mockRejectedValue(refusal("You can see VM 'council server' but not manage it"))
    render(<VmCompaniesSection vm={machine()} />)

    fireEvent.click(screen.getByRole('checkbox', { name: 'Acme Corp' }))
    fireEvent.click(screen.getByRole('button', { name: 'Save companies' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('but not manage it')
    expect(screen.getByRole('checkbox', { name: 'Acme Corp' })).toBeChecked()
    expect(screen.getByRole('button', { name: 'Save companies' })).toBeEnabled()
    expect(toastSuccess).not.toHaveBeenCalled()
  })
})
