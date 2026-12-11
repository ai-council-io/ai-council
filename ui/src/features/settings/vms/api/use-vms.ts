import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type {
  CreateVMRequest,
  CreateVMResponse,
  DeveloperVM,
  ListVMsResponse,
  SetVMCompaniesRequest,
  SetVMHostRequest,
  ToolkitUpdateResponse,
} from '@/types/api'
import { TOOLKIT_UPDATING, isToolkitFailure } from '../toolkit-status'

// Drives Settings → Developer VMs (T3.3.c, ADR-025). Thin wrappers over
// the api-gateway /api/v1/vms REST surface (T3.3.b). The agent JWT is
// returned by the create mutation once — callers must surface it
// immediately and drop their own reference afterwards; there is no
// "re-fetch the token" endpoint.

const VMS_QUERY_KEY = ['settings', 'developer-vms'] as const

// T-VMU — VMs whose toolkit update we kicked from this client and are still
// watching.  This fixes a real race: the orchestrator persists
// `update_status='updating'` asynchronously (its first workflow activity runs
// a beat AFTER the POST returns), so a refetch right after the click can read
// the pre-update status and polling would never start.  We instead keep
// polling while a VM is watched here, dropping it only once the row reaches
// the target bundle, reports a failure (after we've seen it go `updating`), or
// never confirms within a bound.
//
// This is ephemeral client-side state — "VMs I'm actively polling" — so it
// lives in a module-level map, NOT the React Query cache (whose entries are
// subject to gcTime).  Re-arming the poll is driven by the optimistic write to
// VMS_QUERY_KEY, so the map itself need not be reactive; it survives remounts,
// which lets polling resume if the user navigates away and back mid-update.
interface PendingWatch {
  /** True once a server read shows this update under way — the row in `updating`,
   *  or a terminal status stamped after the click — only then is a failure status
   *  trustworthy as *our* result rather than a stale prior one. */
  confirmed: boolean
  startedAt: number
  /** The row's `toolkit_updated_at` when the update was kicked — the server's own
   *  clock, so no browser skew. Only a terminal transition stamps it, so a larger
   *  value means the row reached a verdict after the click: a refusal the VM sends
   *  back within a second lands between two polls and is never seen `updating`. */
  baselineUpdatedAt: number
}

const toolkitWatches = new Map<string, PendingWatch>()

/** @internal test-only — reset the module-level watch set between tests. */
export function __clearToolkitWatches(): void {
  toolkitWatches.clear()
}

/** How long to keep polling for the orchestrator to acknowledge a kicked
 *  update (flip the row to `updating`).  The workflow's first activity runs
 *  within seconds; this only guards against the orchestrator being down so we
 *  don't poll forever. */
const CONFIRM_TIMEOUT_MS = 60_000

/** A VM has reached its update target once the installed bundle matches the
 *  latest available one (this is exactly when the "update available" badge
 *  would clear). */
function reachedTarget(vm: DeveloperVM): boolean {
  return Boolean(vm.latest_bundle_id) && vm.installed_bundle_id === vm.latest_bundle_id
}

/** Start watching an update just kicked from this client, remembering the row's
 *  `toolkit_updated_at` from the list as it stood at the click. */
function watchKickedUpdate(vmId: string, list: ListVMsResponse | undefined): void {
  const kicked = list?.vms.find((vm) => vm.id === vmId)
  toolkitWatches.set(vmId, {
    confirmed: false,
    startedAt: Date.now(),
    baselineUpdatedAt: kicked?.toolkit_updated_at ?? 0,
  })
}

/** Drop watches that have settled: target reached, confirmed-then-failed, the
 *  VM vanished (revoked), or never confirmed within the bound.  Called after
 *  every fetch so polling self-terminates. */
function reconcileWatches(vms: DeveloperVM[], now: number): void {
  if (toolkitWatches.size === 0) return
  for (const [id, watch] of toolkitWatches) {
    const vm = vms.find((v) => v.id === id)
    if (!vm) {
      toolkitWatches.delete(id)
      continue
    }
    const confirmed = watch.confirmed
      || vm.update_status === TOOLKIT_UPDATING
      || vm.toolkit_updated_at > watch.baselineUpdatedAt
    const failed = confirmed && isToolkitFailure(vm.update_status)
    const gaveUp = !confirmed && now - watch.startedAt > CONFIRM_TIMEOUT_MS

    if (reachedTarget(vm) || failed || gaveUp) {
      toolkitWatches.delete(id)
    } else {
      watch.confirmed = confirmed
    }
  }
}

export function useVMs() {
  return useQuery<ListVMsResponse>({
    queryKey: VMS_QUERY_KEY,
    queryFn: async () => {
      const resp = await apiClient.get<ListVMsResponse>('/vms')
      reconcileWatches(resp.data.vms, Date.now())
      // Keep a kicked-but-still-watched VM showing `updating` so the row never
      // flickers back to "available" during the window before the orchestrator
      // has persisted the status.  Once the watch settles (target reached or
      // failed) `reconcileWatches` has dropped it, so the real status shows.
      if (toolkitWatches.size === 0) return resp.data
      return {
        ...resp.data,
        vms: resp.data.vms.map((v) =>
          toolkitWatches.has(v.id)
          && v.update_status !== TOOLKIT_UPDATING
          && !reachedTarget(v)
            ? { ...v, update_status: TOOLKIT_UPDATING }
            : v,
        ),
      }
    },
    staleTime: 15_000,
    // While any VM is updating (server-reported or optimistic) OR we're still
    // watching a kicked update locally, poll every 5s so the status + "update
    // available" badge resolve live; otherwise leave it to the 15s staleTime.
    refetchInterval: (query) => {
      const anyUpdating
        = query.state.data?.vms.some((vm) => vm.update_status === TOOLKIT_UPDATING) ?? false
      return anyUpdating || toolkitWatches.size > 0 ? 5_000 : false
    },
    // The person clicked update and is waiting for the badge to resolve, so
    // the poll survives a hidden tab. Only reached while something IS
    // updating — the function above returns false otherwise, so this costs
    // nothing on an idle list.
    refetchIntervalInBackground: true,
  })
}

export function useCreateVM() {
  const qc = useQueryClient()
  return useMutation<CreateVMResponse, Error, CreateVMRequest>({
    mutationFn: async (body) => {
      const resp = await apiClient.post<CreateVMResponse>('/vms', body)
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: VMS_QUERY_KEY })
    },
  })
}

export function useRevokeVM() {
  const qc = useQueryClient()
  return useMutation<void, Error, { vm_id: string }>({
    mutationFn: async ({ vm_id }) => {
      await apiClient.delete(`/vms/${encodeURIComponent(vm_id)}`)
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: VMS_QUERY_KEY })
    },
  })
}

/** DELETE /vms/{id}?purge=true — permanently remove an already-revoked VM
 *  from the registry (hard delete + token-ledger cascade). Distinct from
 *  {@link useRevokeVM}, which only soft-flips the status. The server refuses
 *  (409) if the VM has not been revoked first, so the UI only surfaces this
 *  action on revoked rows. */
export function useDeleteVM() {
  const qc = useQueryClient()
  return useMutation<void, Error, { vm_id: string }>({
    mutationFn: async ({ vm_id }) => {
      await apiClient.delete(`/vms/${encodeURIComponent(vm_id)}?purge=true`)
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: VMS_QUERY_KEY })
    },
  })
}


export interface SetVMHostVars extends SetVMHostRequest {
  vm_id: string
}


/** PUT /vms/{id}/host — operator-driven vm_host registration
 *  (T10.4.followup-b.1).  Returns the refreshed DeveloperVM row;
 *  the cache is invalidated so the settings table picks it up on
 *  the next refetch. */
export function useSetVMHost() {
  const qc = useQueryClient()
  return useMutation<DeveloperVM, Error, SetVMHostVars>({
    mutationFn: async ({ vm_id, vm_host }) => {
      const resp = await apiClient.put<DeveloperVM>(
        `/vms/${encodeURIComponent(vm_id)}/host`,
        { vm_host },
      )
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: VMS_QUERY_KEY })
    },
  })
}


export interface SetVMCompaniesVars extends SetVMCompaniesRequest {
  vm_id: string
}

/** PUT /vms/{id}/companies — the companies whose members may run tasks on the VM (RN-D21).
 *  Returns the refreshed DeveloperVM row, whose set is what the server kept. */
export function useSetVMCompanies() {
  const qc = useQueryClient()
  return useMutation<DeveloperVM, Error, SetVMCompaniesVars>({
    mutationFn: async ({ vm_id, company_ids }) => {
      const resp = await apiClient.put<DeveloperVM>(
        `/vms/${encodeURIComponent(vm_id)}/companies`,
        { company_ids },
      )
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: VMS_QUERY_KEY })
    },
  })
}


interface UpdateToolkitContext {
  previous?: ListVMsResponse
}

/** POST /vms/{id}/toolkit/update — fire the remote toolkit update toward the
 *  latest bundle (T-VMU).  Fire-and-forget: the orchestrator drives the VM and
 *  reports back via the row's `update_status`/`installed_bundle_id`.
 *
 *  To make the UI react the instant the operator clicks — and to survive the
 *  race where the orchestrator hasn't yet persisted `updating` — we
 *  optimistically flip the row to `updating` and register a watch so `useVMs`
 *  keeps polling until the update settles (see `toolkitWatches`). */
export function useUpdateToolkit() {
  const qc = useQueryClient()
  return useMutation<
    ToolkitUpdateResponse,
    Error,
    { vm_id: string },
    UpdateToolkitContext
  >({
    mutationFn: async ({ vm_id }) => {
      const resp = await apiClient.post<ToolkitUpdateResponse>(
        `/vms/${encodeURIComponent(vm_id)}/toolkit/update`,
      )
      return resp.data
    },
    onMutate: async ({ vm_id }) => {
      // Don't let an in-flight list fetch clobber the optimistic write.
      await qc.cancelQueries({ queryKey: VMS_QUERY_KEY })
      const previous = qc.getQueryData<ListVMsResponse>(VMS_QUERY_KEY)
      qc.setQueryData<ListVMsResponse>(VMS_QUERY_KEY, (old) =>
        old
          ? {
              ...old,
              vms: old.vms.map((vm) =>
                vm.id === vm_id
                  ? { ...vm, update_status: TOOLKIT_UPDATING, update_error: '' }
                  : vm,
              ),
            }
          : old,
      )
      watchKickedUpdate(vm_id, previous)
      return { previous }
    },
    onError: (_err, { vm_id }, ctx) => {
      // The request never landed (e.g. 409 already-in-flight, agent offline):
      // roll back the optimistic flip and stop watching.
      if (ctx?.previous) {
        qc.setQueryData(VMS_QUERY_KEY, ctx.previous)
      }
      toolkitWatches.delete(vm_id)
    },
    // No onSettled invalidate: the watch-armed 5s poll reconciles against the
    // server, which avoids a flicker back to the pre-update status during the
    // window before the orchestrator persists `updating`.
  })
}
