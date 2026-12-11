import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

/** What one pass of the vector index reconcile did in one collection (ADR-191). */
export interface VectorCollectionTally {
  name: string
  scanned: number
  /** Removed: the point's FQN names no node. */
  removed_absent: number
  /** Removed: only a knowledge entry the graph soft-deleted carries the FQN. */
  removed_retired: number
  /** Left: the source is live, or the pass could not tell. */
  kept: number
  /** Left: the point carries no FQN to judge it by. */
  without_fqn: number
  /** Pages that could not be read or judged; nothing on them was removed. */
  unreadable_pages: number
  /** Judged removable twice, but the delete failed; the next pass tries again. */
  not_removed: number
  /** Up to 20 of the FQNs removed, for a person to recognise what went. */
  removed_examples: string[]
}

export interface VectorReconcilePass {
  started_at: string | null
  finished_at: string | null
  interval_seconds: number
  /** Why the pass did not look at everything; null when it did. */
  failure: string | null
  collections: VectorCollectionTally[]
}

export interface MoveFailure {
  point_id: string
  reason: string
}

/** A generation being built beside the serving one, for another model (ADR-199). */
export interface GenerationMove {
  physical: string
  model: string
  stage: 'copying' | 'verifying_old' | 'verifying_new' | 'blocked'
  copied: number
  /** Points that could not be carried; a blocked move names the first of them. */
  failed: number
  failures: MoveFailure[]
  /** The last step that raised, retried since; null when the last step went through. */
  last_error: string | null
  started_at: string | null
  updated_at: string | null
}

/** What serves one logical collection, and the move to the registry's model if one is on. */
export interface CollectionGeneration {
  collection: string
  physical: string
  /** The model that built the serving generation — the scale its cosines are on. */
  model: string
  /** The model the code registry names; differs only while a move is on or blocked. */
  registered_model: string
  /** Points in the serving generation; null when it could not be counted. */
  points: number | null
  /** The rollback point the last switch left. */
  previous_physical: string | null
  previous_model: string | null
  building: GenerationMove | null
}

/** The latest pass of the reconcile, the latest that removed something, and what serves each collection. */
export interface VectorIndexReport {
  /** False: no pass has run yet — not the same as a pass that removed nothing. */
  reconciled: boolean
  latest: VectorReconcilePass | null
  /** Null when no pass ever removed a point. */
  last_removal: VectorReconcilePass | null
  /** Null, with `generations_error`, when vector-service could not be asked — never an empty list. */
  generations: CollectionGeneration[] | null
  generations_error: string | null
}

/** The report changes once an hour; the page reads it at its own pace. */
export function useVectorIndex() {
  return useQuery({
    queryKey: ['vector-index'],
    queryFn: async () => {
      const { data } = await apiClient.get<VectorIndexReport>('/admin/vector-index')
      return data
    },
    refetchInterval: 60_000,
    // No `refetchIntervalInBackground`: this is a panel, and the pause a
    // hidden tab imposes is CORRECT here — nobody is waiting on an outcome;
    // the pass itself runs once an hour. What bounds the staleness on RETURN
    // is this interval, not a focus refetch: nothing here sets
    // `refetchOnWindowFocus`, so it keeps the library default of true — and
    // that only fires on STALE data, which `defaultQueryOptions`' five-minute
    // `staleTime` prevents. Stated rather than left to the default, because the
    // default is also what a site that DOES need the flag looks like.
  })
}
