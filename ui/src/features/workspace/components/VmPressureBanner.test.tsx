/**
 * What this strip must NOT do is most of its design.
 *
 * A warning that appears on every task stops being read. So it fires only when
 * the disk is genuinely tight, only on a reading recent enough to still be true,
 * and never for a VM that is not reporting at all.
 */
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { describe, expect, it } from 'vitest'
import { VmPressureBanner } from './VmPressureBanner'
import type { DeveloperVM } from '@/types/api'

const GIB = 1024 ** 3
const NOW = 1_786_000_000

function vm(over: Partial<DeveloperVM> = {}): DeveloperVM {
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
    installed_bundle_id: '',
    agent_version: '',
    update_status: '',
    update_error: '',
    toolkit_updated_at: 0,
    requested_bundle_id: '',
    latest_bundle_id: '',
    latest_display_version: '',
    cpu_pct: 0,
    mem_used_bytes: 0,
    mem_total_bytes: 16 * GIB,
    disk_used_bytes: 10 * GIB,
    disk_total_bytes: 39 * GIB,
    resources_at: NOW,
    // ADR-120: every `GET /vms` row says whether the caller may act on it.
    may_manage: true,
    // RN-D21: and whether they may run a task on it, and which companies it is open to.
    may_run_tasks: true,
    shared_company_ids: [],
    placement: 'vm',
    ...over,
  }
}

function show(over: Partial<DeveloperVM> = {}, now = NOW) {
  return render(
    <MemoryRouter>
      <VmPressureBanner vm={vm(over)} now={now} />
    </MemoryRouter>
  )
}

describe('it stays quiet unless there is something to act on', () => {
  it('says nothing about a roomy disk', () => {
    show({ disk_used_bytes: 10 * GIB })

    expect(screen.queryByTestId('vm-pressure-banner')).not.toBeInTheDocument()
  })

  it('says nothing when there is no VM', () => {
    render(
      <MemoryRouter>
        <VmPressureBanner vm={undefined} />
      </MemoryRouter>
    )

    expect(screen.queryByTestId('vm-pressure-banner')).not.toBeInTheDocument()
  })

  it('says nothing about a VM that is not reporting', () => {
    // Silence is honest here. An "unknown" strip on every task would be noise,
    // and the VM page is where a missing agent gets diagnosed.
    show({ resources_at: 0, disk_used_bytes: 37 * GIB })

    expect(screen.queryByTestId('vm-pressure-banner')).not.toBeInTheDocument()
  })

  it('says nothing on a stale reading, however alarming', () => {
    // An hour-old 95 % describes a machine nobody has heard from since. Asserting
    // it as current would be claiming a state no one has observed.
    show({ disk_used_bytes: 37 * GIB }, NOW + 3600)

    expect(screen.queryByTestId('vm-pressure-banner')).not.toBeInTheDocument()
  })
})

describe('when it does fire, it names the fact and the consequence', () => {
  it('warns with free space, not just a percentage', () => {
    // 32 of 39 GB — over the 80 % warn line.
    show({ disk_used_bytes: 32 * GIB })

    const banner = screen.getByTestId('vm-pressure-banner')
    expect(banner).toHaveTextContent('laptop disk 82% full')
    expect(banner).toHaveTextContent('7.0G free')
    expect(banner).toHaveTextContent(/run out of room while building/)
  })

  it('escalates the wording at the level that actually broke a task', () => {
    // 37 of 39 GB — the reading on council-vm-laptop, 2026-08-10.
    show({ disk_used_bytes: 37 * GIB })

    const banner = screen.getByTestId('vm-pressure-banner')
    expect(banner).toHaveTextContent('95% full')
    expect(banner).toHaveTextContent(/fail to build or start its stack/)
    expect(banner.className).toContain('red')
  })

  it('offers the one place the numbers live', () => {
    show({ disk_used_bytes: 37 * GIB })

    expect(screen.getByRole('link', { name: 'View VM' })).toHaveAttribute(
      'href',
      '/settings/vms'
    )
  })

  it('is announced, and never colour alone', () => {
    show({ disk_used_bytes: 37 * GIB })

    const banner = screen.getByTestId('vm-pressure-banner')
    expect(banner).toHaveAttribute('role', 'status')
    expect(banner.querySelector('svg')).toBeInTheDocument()
  })
})
