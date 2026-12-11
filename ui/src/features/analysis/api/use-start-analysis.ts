import { useMutation } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { StartAnalysisRequest, AnalysisResponse } from '@/types/api'

export function useStartAnalysis() {
  return useMutation({
    mutationFn: async (data: StartAnalysisRequest) => {
      const { data: response } = await apiClient.post<AnalysisResponse>('/analysis', data)
      return response
    },
  })
}
