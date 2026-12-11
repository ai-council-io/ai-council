import { useMutation, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

export function useCancelAnalysis() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async (jobId: string) => {
      const resp = await apiClient.post(`/analysis/${jobId}/cancel`)
      return resp.data
    },
    onSuccess: (_data, jobId) => {
      queryClient.invalidateQueries({ queryKey: ['analysis-progress', jobId] })
    },
  })
}
