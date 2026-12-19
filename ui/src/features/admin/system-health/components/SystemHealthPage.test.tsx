import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import SystemHealthPage from './SystemHealthPage'
import type { HostProcessesResponse } from '../api/use-host-processes'
import type { SystemHealthResponse } from '../api/use-system-health'

const mockUseSystemHealth = vi.fn()
vi.mock('../api/use-system-health', () => ({
  useSystemHealth: () => mockUseSystemHealth(),
}))

// Every tab's mark reads its own report, live whichever tab is open, so the page asks each one
// itself. Pinned here to CLEAN reports; each report's own states are covered in its section's test
// file and in tab-marks.test.ts, and only the PLACE and the PATH of a mark are asked below.
vi.mock('../api/use-response-fidelity', () => ({
  useResponseFidelity: () => ({
    data: {
      routes_watched: 127, routes_observable: 67, routes_observed: 12, routes_with_drops: 0,
      responses_observed: 340, since_process_start: true, routes: [],
    },
    isError: false,
  }),
}))
vi.mock('../api/use-agent-impediments', () => ({
  useAgentImpediments: () => ({ data: { impediments: [], runs_examined: 128 }, isError: false }),
  // The section calls this unconditionally; a mock that omits it fails at render.
  useDismissImpediment: () => ({ mutate: vi.fn(), isPending: false, variables: undefined }),
}))
let hosts: { data?: HostProcessesResponse; isError: boolean }
vi.mock('../api/use-host-processes', () => ({ useHostProcesses: () => hosts }))
vi.mock('../api/use-knowledge-review', () => ({
  useKnowledgeReview: () => ({ data: { projects: [] }, isError: false }),
}))
vi.mock('../api/use-orphan-data', () => ({
  useOrphanData: () => ({
    data: { swept: true, failure: null, orphans: [] }, isError: false,
  }),
}))
vi.mock('../api/use-vector-index', () => ({
  useVectorIndex: () => ({
    data: { reconciled: true, latest: { failure: null, collections: [] } }, isError: false,
  }),
}))

vi.mock('@/features/machines/api/use-machines', () => ({
  useEveryMachine: () => ({ data: { machines: [] }, isError: false }),
}))

// The sections carry their own tests; here only their PLACE is asked.
vi.mock('./MachinesSection', () => ({
  MachinesSection: () => <div data-testid="machines-section" />,
}))
vi.mock('./OrphanDataSection', () => ({
  OrphanDataSection: () => <div data-testid="orphan-data-section" />,
}))
vi.mock('./ProjectArchivesSection', () => ({
  ProjectArchivesSection: () => <div data-testid="project-archives-section" />,
}))
vi.mock('./VectorIndexSection', () => ({
  VectorIndexSection: () => <div data-testid="vector-index-section" />,
}))
vi.mock('./KnowledgeReviewSection', () => ({
  KnowledgeReviewSection: () => <div data-testid="knowledge-review-section" />,
}))
vi.mock('./HostProcessesSection', () => ({
  HostProcessesSection: () => <div data-testid="host-processes-section" />,
}))

/** The address as the router holds it, read off the page rather than kept in a test variable. */
function Where() {
  return <output data-testid="location">{useLocation().search}</output>
}

function open(at = '/admin/system-health') {
  render(
    <MemoryRouter initialEntries={[at]}>
      <QueryClientProvider client={new QueryClient()}><SystemHealthPage /></QueryClientProvider>
      <Where />
    </MemoryRouter>,
  )
}

function give(data: SystemHealthResponse) {
  mockUseSystemHealth.mockReturnValue({
    data, isLoading: false, isError: false, isFetching: false, refetch: vi.fn(),
  })
}

function healthy(over: Partial<SystemHealthResponse> = {}) {
  give({ reachable: true, unreachable_reason: '', alerts: [], targets_up: 11, targets_down: 0, ...over })
}

function tab(name: RegExp): HTMLElement {
  return screen.getByRole('tab', { name })
}

function choose(name: RegExp) {
  fireEvent.mouseDown(tab(name), { button: 0 })
}

beforeEach(() => {
  hosts = {
    data: {
      reachable: true, unreachable_reason: '',
      processes: [{
        process: 'claude-bridge', instance: 'h:9100', scrape_up: true, calls: {},
        latest_call_outcome: 'answered', latest_call_at: 't', latest_answer_at: 't',
        latest_failure_at: '', latest_failure_outcome: '', latest_failure_reason: '',
        base_url: '', answered_by: '',
      }],
    },
    isError: false,
  }
})

describe('an unreachable watchdog does not read as a healthy stack', () => {
  // The whole reason this page exists. Both states show zero alerts, so if they
  // render the same way the page reports health it never measured.
  it('says it does not know, and never says nothing is firing', () => {
    give({
      reachable: false, unreachable_reason: 'ConnectError: Connection refused',
      alerts: [], targets_up: 0, targets_down: 0,
    })
    open()

    expect(screen.getByText(/does not know anything/i)).toBeInTheDocument()
    expect(screen.getByText(/NOT the statement that nothing is wrong/i)).toBeInTheDocument()
    expect(screen.queryByText(/Nothing is firing/i)).not.toBeInTheDocument()
    expect(tab(/Alerts/)).toHaveTextContent('no answer')
  })

  it('carries the cause, so the admin is not sent to a container log', () => {
    give({
      reachable: false, unreachable_reason: 'ReadTimeout: timed out',
      alerts: [], targets_up: 0, targets_down: 0,
    })
    open()
    expect(screen.getByText(/ReadTimeout: timed out/)).toBeInTheDocument()
  })

  it('CONTROL — a reachable, quiet stack DOES say nothing is firing', () => {
    healthy()
    open()
    expect(screen.getByText(/Nothing is firing/i)).toBeInTheDocument()
    expect(screen.queryByText(/does not know anything/i)).not.toBeInTheDocument()
    expect(tab(/Alerts/)).toHaveTextContent('nothing firing')
  })
})

describe('an alert arrives with what to do about it', () => {
  it('renders the rule’s own summary and description, and the tab counts it', () => {
    healthy({
      alerts: [{
        name: 'ServiceDown', severity: 'critical', state: 'firing', target: 'rag-service',
        summary: 'rag-service has not answered a scrape for 2 minutes',
        description: 'Check docker ps -a, then the container log.',
        active_since: '2026-08-27T16:00:00Z', labels: {},
      }],
      targets_up: 10, targets_down: 1,
    })
    open()

    expect(screen.getByText('ServiceDown')).toBeInTheDocument()
    expect(screen.getByText(/has not answered a scrape/i)).toBeInTheDocument()
    // A name with no next step sends the reader to a log, which is what this replaces.
    expect(screen.getByText(/Check docker ps -a/i)).toBeInTheDocument()
    expect(tab(/Alerts/)).toHaveTextContent('1 firing')
  })
})

describe('the page is split into tabs, and a closed tab still says what needs a look', () => {
  it('names six areas, one open at a time', () => {
    healthy()
    open()
    expect(screen.getAllByRole('tab').map((t) => t.getAttribute('data-tab'))).toEqual([
      'alerts', 'claude-cli', 'jobs', 'knowledge-review', 'data', 'machines',
    ])
    expect(tab(/Alerts/)).toHaveAttribute('aria-selected', 'true')
    expect(screen.queryByTestId('host-processes-section')).not.toBeInTheDocument()
  })

  it('a Claude CLI that stopped answering shows on its tab while Alerts is open', () => {
    healthy()
    const row = hosts.data!.processes[0]
    hosts = { data: { ...hosts.data!, processes: [{ ...row, latest_call_outcome: 'error_result' }] }, isError: false }
    open()
    const cli = tab(/Claude CLI/)
    expect(cli).toHaveAttribute('aria-selected', 'false')
    expect(cli).toHaveTextContent('1 not answering')
    expect(cli).toHaveAttribute('data-tone', 'attention')
  })

  it('a report nobody could read marks its tab unknown, never quiet', () => {
    healthy()
    hosts = { data: undefined, isError: true }
    open()
    expect(tab(/Claude CLI/)).toHaveAttribute('data-tone', 'unknown')
    expect(tab(/Claude CLI/)).toHaveTextContent('not read')
  })
})

describe('the open tab lives in the address', () => {
  it('opens the tab the address names', () => {
    healthy()
    open('/admin/system-health?tab=data')
    expect(tab(/Data/)).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByRole('button', { name: 'Check forge hosts' })).toBeVisible()
    expect(screen.getByTestId('orphan-data-section')).toBeInTheDocument()
  })

  it('writes the tab a person opens into the address', () => {
    healthy()
    open()
    choose(/Knowledge review/)
    expect(screen.getByTestId('location')).toHaveTextContent('?tab=knowledge-review')
    expect(screen.getByTestId('knowledge-review-section')).toBeInTheDocument()
  })

  it('an address naming no tab opens Alerts', () => {
    healthy()
    open('/admin/system-health?tab=nonsense')
    expect(tab(/Alerts/)).toHaveAttribute('aria-selected', 'true')
  })
})

describe('project data is reported whatever the watchdog does (ADR-180, ADR-191, ADR-195)', () => {
  // Data left behind, archives and the vector index report come from state-service, the knowledge
  // review from graph-service. A Prometheus outage — or a failed watchdog request — says nothing
  // about them, so it must not hide them.
  it('shows the data tab when the watchdog request failed', () => {
    mockUseSystemHealth.mockReturnValue({
      data: undefined, isLoading: false, isError: true, isFetching: false, refetch: vi.fn(),
    })
    open('/admin/system-health?tab=data')
    for (const name of ['Project data left behind', 'Deleted projects', 'Vector index']) {
      expect(screen.getByRole('heading', { name })).toBeInTheDocument()
    }
    for (const id of ['orphan-data-section', 'project-archives-section', 'vector-index-section']) {
      expect(screen.getByTestId(id)).toBeInTheDocument()
    }
    expect(tab(/Alerts/)).toHaveTextContent('not read')
  })

  it('shows the knowledge review and the host processes on their tabs', () => {
    mockUseSystemHealth.mockReturnValue({
      data: undefined, isLoading: false, isError: true, isFetching: false, refetch: vi.fn(),
    })
    open('/admin/system-health?tab=knowledge-review')
    expect(screen.getByTestId('knowledge-review-section')).toBeInTheDocument()
    choose(/Claude CLI/)
    expect(screen.getByRole('heading', { name: 'Host processes and the model' })).toBeInTheDocument()
    expect(screen.getByTestId('host-processes-section')).toBeInTheDocument()
  })
})

describe('the blind spot is stated on the tab whose signals it limits', () => {
  // A green tab means "the WATCHED targets are fine". A reader who does not know what is unwatched
  // reads it as "the stack is fine".
  it('alerts: a datastore is watched only through its owner, and nothing is paged', () => {
    healthy()
    open()
    const panel = screen.getByRole('tabpanel')
    expect(within(panel).getByText(/watched only through the service that owns it/i)).toBeInTheDocument()
    expect(within(panel).getByText('DatastoreUnreachable')).toBeInTheDocument()
    expect(within(panel).getByText(/a bundled analyzer's, Redis and NATS are asked by nobody here/i)).toBeInTheDocument()
    expect(within(panel).getByText(/no mail, chat or paging channel/i)).toBeInTheDocument()
  })

  // 2026-10-06: the disk filled in steps (deploys) and then sat flat, so a rule that read only the
  // trend never fired. The level rules exist since; the page names them and the one filesystem.
  it('alerts: the disk is watched by level and by trend, on one filesystem', () => {
    healthy()
    open()
    expect(screen.getByText('ClonesFilesystemLow')).toBeInTheDocument()
    expect(screen.getByText('ClonesFilesystemCritical')).toBeInTheDocument()
    expect(screen.getByText('ClonesFilesystemFillingUp')).toBeInTheDocument()
  })

  // The host agent-job-worker was absent for four days (2026-09-11..15) while this page read
  // "Nothing is firing": Prometheus never scrapes a worker outside the stack.
  it('alerts: a worker outside the stack is watched through Temporal, and what that cannot see', () => {
    healthy()
    open()
    expect(screen.getByText(/a missing worker is still watched/i)).toBeInTheDocument()
    expect(screen.getByText('JobNotPickedUp')).toBeInTheDocument()
    expect(screen.getByText(/a worker that took a job and failed it/i)).toBeInTheDocument()
    expect(screen.getByText('WorkflowKeepsFailing')).toBeInTheDocument()
    // The waiting alarm was withdrawn (KC-2.21): the paragraph names the rule that exists.
    expect(screen.getByText('KnowledgeReviewNotWatched')).toBeInTheDocument()
    expect(screen.queryByText('KnowledgeReviewWaitsPastAlarm')).not.toBeInTheDocument()
  })

  // RN-1.0: the host processes are scraped now, and the Claude CLI tab is only as good as its calls.
  it('Claude CLI: what the host-process rows cannot see', () => {
    healthy()
    open('/admin/system-health?tab=claude-cli')
    const panel = screen.getByRole('tabpanel')
    expect(within(panel).getByText('ModelUnreachable')).toBeInTheDocument()
    expect(within(panel).getByText(/what this tab cannot see/i)).toBeInTheDocument()
    expect(within(panel).getByText(/never on a schedule/i)).toBeInTheDocument()
  })

  it('gateway and jobs: an old worker and a healthy run look the same in what jobs report', () => {
    healthy()
    open('/admin/system-health?tab=jobs')
    expect(within(screen.getByRole('tabpanel')).getByText(/an old worker and a healthy run look/i)).toBeInTheDocument()
  })
})
