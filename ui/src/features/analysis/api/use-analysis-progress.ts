import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { AnalysisProgressResponse } from '@/types/api'

export function useAnalysisProgress(jobId: string | undefined) {
  return useQuery({
    queryKey: ['analysis-progress', jobId],
    queryFn: async () => {
      const { data } = await apiClient.get<AnalysisProgressResponse>(`/analysis/${jobId}`)
      return data
    },
    enabled: !!jobId,
    refetchInterval: (query) => {
      const status = query.state.data?.status
      if (status === 'COMPLETED' || status === 'FAILED' || status === 'CANCELLED') return false
      return 2000
    },
    // A hidden tab keeps reading, and here that is not a nicety.
    //
    // TanStack Query pauses `refetchInterval` on a hidden document unless this
    // is set, and the default is false. An analysis takes from twenty seconds to
    // eleven minutes on this project's own measurements, so switching away is
    // what a person actually does — and this page has no clock of its own, so
    // what freezes is the PROGRESS BAR.
    //
    // A bar stuck at 61% is the signature of a failure this project has already
    // had: rows sitting at `ANALYZING` 61% for three days, and an analysis that
    // ran 31 minutes in silence. So a healthy run and a wedged one render
    // identically, and the reasonable response — restart it — is the wrong one.
    //
    // Found by the peer session `ai-council-f1`, sweeping every `refetchInterval`
    // in `ui/src` after the same library default was measured live on the
    // review-run poll (86.6 s of silence, one read at dispatch, the next 140 ms
    // after visibility was forced back).
    refetchIntervalInBackground: true,
  })
}
