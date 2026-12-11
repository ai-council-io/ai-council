/**
 * The distinction this component exists to hold: unknown is not zero.
 *
 * A VM that has never reported resources and a healthy idle VM produce the same
 * numbers — 0 % across the board. Rendering them the same way is how an operator
 * concludes a machine is fine when in fact nothing is being measured, which is
 * the state every VM was in before 2026-08-10 while one of them filled its disk
 * to 95 % and wedged a live task.
 */
import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { VmResources } from './VmResources'
import { formatBytes, pct, severityOf } from './vm-resources.lib'
import type { DeveloperVM } from '@/types/api'

const GIB = 1024 ** 3

function vm(over: Partial<DeveloperVM> = {}): DeveloperVM {
  return {
    id: 'vm-1',
    user_id: 'u-1',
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
    mem_total_bytes: 0,
    disk_used_bytes: 0,
    disk_total_bytes: 0,
    resources_at: 0,
    ...over,
  } as DeveloperVM
}

describe('unknown is not zero', () => {
  it('says "no data" for a VM that has never reported', () => {
    render(<VmResources vm={vm({ resources_at: 0 })} />)

    expect(screen.getByTestId('vm-resources-none-vm-1')).toBeInTheDocument()
    expect(screen.queryByTestId('vm-resources-vm-1')).not.toBeInTheDocument()
  })

  it('draws meters for an idle VM that IS reporting', () => {
    // Same zeros as above for cpu/mem — only resources_at differs, and that is
    // the whole point: it is the discriminator.
    render(
      <VmResources
        vm={vm({
          resources_at: 1000,
          cpu_pct: 0,
          mem_used_bytes: 0,
          mem_total_bytes: 16 * GIB,
          disk_used_bytes: 1 * GIB,
          disk_total_bytes: 39 * GIB,
        })}
        now={1000}
      />
    )

    expect(screen.getByTestId('vm-resources-vm-1')).toBeInTheDocument()
    expect(screen.queryByTestId('vm-resources-none-vm-1')).not.toBeInTheDocument()
    expect(screen.getByTestId('vm-cpu-vm-1')).toHaveTextContent('0%')
  })

  it('prints a dash for a metric the reporting VM could not measure', () => {
    // No /proc/meminfo: the VM reports, but memory is unknown. An empty bar
    // would read as 0 %.
    render(
      <VmResources
        vm={vm({ resources_at: 1000, mem_total_bytes: 0, disk_total_bytes: 39 * GIB })}
        now={1000}
      />
    )

    expect(screen.getByTestId('vm-mem-vm-1')).toHaveTextContent('—')
    expect(screen.queryByTestId('vm-mem-vm-1-bar')).not.toBeInTheDocument()
  })
})

describe('the trace replaces the bar, never joins it', () => {
  const reporting = {
    resources_at: 1,
    disk_used_bytes: 20 * GIB,
    disk_total_bytes: 39 * GIB,
    mem_total_bytes: 16 * GIB,
  }

  it('shows a bar when there is no history to draw', () => {
    render(<VmResources vm={vm(reporting)} now={1} />)

    expect(screen.getByTestId('vm-disk-vm-1-bar')).toBeInTheDocument()
    expect(screen.queryByRole('img')).not.toBeInTheDocument()
  })

  it('swaps the bar for the trace once an hour exists', () => {
    // Both encode "now" — the trace's right edge IS the current value on a fixed
    // 0..100 domain. Rendering both was redundant and overflowed this column onto
    // the toolkit cell beside it.
    render(
      <VmResources
        vm={vm(reporting)}
        now={1}
        history={{ cpu: [1, 2], mem: [20, 25], disk: [50, 51] }}
      />
    )

    expect(screen.queryByTestId('vm-disk-vm-1-bar')).not.toBeInTheDocument()
    expect(screen.getAllByRole('img')).toHaveLength(3)
  })

  it('keeps the bar when history holds a single point', () => {
    render(
      <VmResources vm={vm(reporting)} now={1} history={{ cpu: [1], mem: [2], disk: [3] }} />
    )

    expect(screen.getByTestId('vm-disk-vm-1-bar')).toBeInTheDocument()
  })

  it('always keeps the number, whichever mark is shown', () => {
    render(
      <VmResources
        vm={vm(reporting)}
        now={1}
        history={{ cpu: [1, 2], mem: [20, 25], disk: [50, 51] }}
      />
    )

    // The percentage in text is what closes the palette validator's contrast
    // WARN: identity and value never depend on the colour.
    expect(screen.getByTestId('vm-disk-vm-1')).toHaveTextContent('51%')
  })
})

describe('colour is earned', () => {
  it('leaves a healthy disk in the muted table tone', () => {
    render(
      <VmResources
        vm={vm({ resources_at: 1, disk_used_bytes: 10 * GIB, disk_total_bytes: 39 * GIB })}
        now={1}
      />
    )

    expect(screen.getByTestId('vm-disk-vm-1-bar').className).toContain(
      'bg-muted-foreground/40'
    )
  })

  it('turns the disk red at the level that wedged a real task', () => {
    // 37 of 39 GB — the exact reading on council-vm-laptop, 2026-08-10.
    render(
      <VmResources
        vm={vm({ resources_at: 1, disk_used_bytes: 37 * GIB, disk_total_bytes: 39 * GIB })}
        now={1}
      />
    )

    const bar = screen.getByTestId('vm-disk-vm-1-bar')
    expect(bar.className).toContain('bg-red-600')
    expect(screen.getByTestId('vm-disk-vm-1')).toHaveTextContent('95%')
  })

  it('shows free space in the disk tooltip, not just the used figure', () => {
    // "95 %" tells an operator there is a problem; "2G free" tells them whether
    // the next stack has anywhere to land.
    render(
      <VmResources
        vm={vm({ resources_at: 1, disk_used_bytes: 37 * GIB, disk_total_bytes: 39 * GIB })}
        now={1}
      />
    )

    expect(screen.getByTestId('vm-disk-vm-1').getAttribute('title')).toContain('2.0G free')
  })
})

describe('a stale reading is not an idle VM', () => {
  it('dims the numbers and says how old they are', () => {
    render(<VmResources vm={vm({ resources_at: 1000, disk_total_bytes: GIB })} now={1000 + 600} />)

    const block = screen.getByTestId('vm-resources-vm-1')
    expect(block.getAttribute('title')).toContain('gone quiet')
    expect(screen.getByTestId('vm-disk-vm-1-bar').className).toContain('opacity-40')
  })

  it('does not dim a fresh reading', () => {
    render(<VmResources vm={vm({ resources_at: 1000, disk_total_bytes: GIB })} now={1005} />)

    expect(screen.getByTestId('vm-resources-vm-1').getAttribute('title')).toBeNull()
  })
})

describe('helpers', () => {
  it('guards percentages against a zero or absurd total', () => {
    expect(pct(1, 0)).toBeNull()
    expect(pct(5, 4)).toBe(100)
    expect(pct(-1, 10)).toBe(0)
  })

  it('grades severity at the documented thresholds', () => {
    expect(severityOf(79)).toBe('ok')
    expect(severityOf(80)).toBe('warn')
    expect(severityOf(90)).toBe('crit')
    expect(severityOf(null)).toBe('ok')
  })

  it('formats bytes in binary units, like every producer of these numbers', () => {
    expect(formatBytes(0)).toBe('0B')
    expect(formatBytes(512)).toBe('512B')
    expect(formatBytes(2 * GIB)).toBe('2.0G')
    expect(formatBytes(39 * GIB)).toBe('39G')
  })
})
