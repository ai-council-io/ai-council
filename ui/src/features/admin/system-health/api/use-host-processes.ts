import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

/**
 * One process on the Council host that spawns the claude CLI (RN-1.0) — facts read off
 * Prometheus by `GET /admin/system-health/host-processes`, nothing decided.
 */
export interface HostProcess {
  /** The scrape job: `claude-bridge` or `agent-job-worker`. */
  process: string
  instance: string
  /** Prometheus' latest scrape of it answered. */
  scrape_up: boolean
  /**
   * Real claude calls since the process started, by how they ended. Empty when the scrape did not
   * answer: the counts went stale with it, and the last ones it had are not what it does now.
   */
  calls: Record<string, number>
  /** How its most recent call ended; '' — no call since it started, NOT "no failures". */
  latest_call_outcome: string
  latest_call_at: string
  latest_answer_at: string
  latest_failure_at: string
  latest_failure_outcome: string
  /** The words that call ended with. */
  latest_failure_reason: string
  /** `ANTHROPIC_BASE_URL` of its latest answered call, without userinfo; '' — Anthropic itself. */
  base_url: string
  /** The model the address said answered; '' when the process does not report it. */
  answered_by: string
}

export interface HostProcessesResponse {
  /** False means Prometheus did not answer, so `processes` says NOTHING. */
  reachable: boolean
  unreachable_reason: string
  processes: HostProcess[]
}

const HOST_PROCESSES_KEY = ['admin', 'system-health', 'host-processes'] as const

/**
 * When the rows can carry a call the check just made. Prometheus scrapes the host processes every
 * 15 s (`infrastructure/configs/prometheus.yml`), so a re-read right after the check usually
 * returns the counts from before it; one more read after a scrape and some slack does not.
 */
const ROWS_AFTER_A_SCRAPE_MS = 20_000

export function useHostProcesses() {
  return useQuery({
    queryKey: HOST_PROCESSES_KEY,
    queryFn: async (): Promise<HostProcessesResponse> => {
      const { data } = await apiClient.get<HostProcessesResponse>(
        '/admin/system-health/host-processes',
      )
      return data
    },
    // The same cadence as the watchdog above it, for the same reason: Prometheus scrapes every
    // 15 s and the page is read while it changes.
    staleTime: 30_000,
    refetchInterval: 30_000,
    // No `refetchIntervalInBackground`: a panel, and the pause a hidden tab imposes is CORRECT
    // here — nobody is waiting on an outcome. The one wait on this section, «Check now», is a
    // mutation that answers inline and does not ride this poll.
  })
}

/** What one «Check now» saw through the host worker's claude — `POST .../connection-check`. */
export interface ConnectionCheck {
  /** answered · not_answered · account_limit */
  verdict: 'answered' | 'not_answered' | 'account_limit'
  /** The words that ended a run no model answered; '' when one did. */
  reason: string
  /** The models the address said answered (message.model). */
  answered_by: string[]
  /** `ANTHROPIC_BASE_URL` the CLI was given, without userinfo; '' — Anthropic itself. */
  base_url: string
  /** What `claude --version` printed; '' when it could not be read. */
  cli_version: string
  /** Why the version could not be read; '' when it was. */
  cli_version_problem: string
  /** How long the model call took. */
  seconds: number
  /** The host process whose claude was asked. */
  process: string
}

/**
 * «Check now»: one real `claude -p` through the host worker. Spends one call of the installation's
 * model — so it runs only when a person presses the button, never on a timer. The worker counts the
 * call like any other, so the process rows are asked again when it settles, and once more after
 * Prometheus has scraped it: otherwise the panel said «did not answer» while the worker's row still
 * said «No claude call since it started» until the next poll (live, 2026-10-30).
 */
export function useConnectionCheck() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (): Promise<ConnectionCheck> => {
      const { data } = await apiClient.post<ConnectionCheck>('/admin/system-health/connection-check')
      return data
    },
    onSettled: () => {
      const rows = () => queryClient.invalidateQueries({ queryKey: HOST_PROCESSES_KEY })
      setTimeout(() => void rows(), ROWS_AFTER_A_SCRAPE_MS)
      return rows()
    },
  })
}
