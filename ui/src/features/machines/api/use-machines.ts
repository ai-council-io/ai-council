import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

/**
 * The computers Council's hooks were installed on, as each last reported itself (HK-7.4, HK-D11).
 *
 * A computer reports when its hooks install and every time they check for an update; Council
 * never learns its name — it is a random id, shown by its owner, the person whose key installed it.
 * "Not fully working" is the computer's own report (`problems`), never a second judgement here.
 */

/** One of Council's functions in one agent, in the words of the computer's hook program (HK-7.11). */
export interface HookMachineFunction {
  id: string
  name: string
  /** What it does for the person, one sentence. */
  what: string
  /** works · partly · absent (the agent has no way) · not-yet (Council's side) · unchecked (never seen live). */
  state: string
  /** The technical reasons for what does not run. */
  why: string[]
}

export interface HookMachineAgent {
  id: string
  name: string
  installed: string[]
  /** "<level>: <why>" for each level Council did not put in, "<hook> hook — <whose shortfall>: <why>" for
   *  each hook of the program the agent cannot run, "<hook> hook (without <part>) — …" for a part one
   *  runs without. */
  missing: string[]
  /** "<level>: <why>" for each level Council put in that was never checked in a live agent (HK-D14). */
  not_checked_live: string[]
  /** Empty where its hooks are not installed, and in a report from an install older than the list. */
  functions: HookMachineFunction[]
}

export interface HookMachine {
  machine_id: string
  platform: string
  os_name: string
  program: string
  self_update: string
  /** What does not fully work, one sentence each, as the computer's hook says it to the person. */
  problems: string[]
  agents: HookMachineAgent[]
  council_version: string
  /** When the build of the hook program that computed this report was made, ISO-8601 UTC; empty in
   *  a report from an install older than the field (HK-7.50). */
  built_at: string
  /** The checkout the hooks are linked to, marked when it has uncommitted changes; empty when the
   *  install came from an archive. A reader tells the two roads apart by it. */
  working_copy: string
  /** That checkout holds a source newer than the build: the numbers here are an older program's. */
  program_stale: boolean
  fully_working: boolean
  owner_id: string
  owner_name: string
  owner_email: string
  first_seen_at: string | null
  reported_at: string | null
  /** No report for longer than `silent_after_hours`: the row says nothing of the computer now. */
  silent: boolean
  silent_after_hours: number
}

export interface HookMachineList {
  machines: HookMachine[]
}

const MINE = ['profile', 'machines'] as const
const EVERY = ['admin', 'system-health', 'machines'] as const

/** The caller's own computers (Profile · View). */
export function useMyMachines(enabled = true) {
  return useQuery<HookMachineList>({
    queryKey: MINE,
    queryFn: async () => (await apiClient.get<HookMachineList>('/profile/machines')).data,
    enabled,
  })
}

/** Every person's computers — the platform administrator's System health. */
export function useEveryMachine() {
  return useQuery<HookMachineList>({
    queryKey: EVERY,
    queryFn: async () => (await apiClient.get<HookMachineList>('/admin/system-health/machines')).data,
    refetchInterval: 60_000,
    // No `refetchIntervalInBackground`: this is a System health panel, and the
    // pause a hidden tab imposes is correct here — nobody is waiting on an
    // outcome. On return the staleness is bounded by this interval, not by a
    // focus refetch: `defaultQueryOptions`' five-minute `staleTime` suppresses it.
  })
}

/** Forget one of the caller's computers; it comes back with its next report. */
export function useRemoveMachine() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (machineId: string) => {
      await apiClient.delete(`/profile/machines/${machineId}`)
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: MINE })
      void queryClient.invalidateQueries({ queryKey: EVERY })
    },
  })
}

/**
 * The version of Council's hooks this Council hands out now — the digest every self-update compares
 * its install with. A computer that reports another one runs an older install.
 */
export function useServedHooksVersion() {
  return useQuery<string>({
    queryKey: ['agent', 'hooks-version'],
    queryFn: async () => {
      const answer = await fetch('/agent/ai-council-hooks.tar.gz.sha256')
      if (!answer.ok) throw new Error(`the hooks archive's digest answered ${answer.status}`)
      return (await answer.text()).trim().split(/\s+/)[0] ?? ''
    },
    retry: false,
  })
}
