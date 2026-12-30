
import { apiGet } from './apiClient'

export const healthService = {
  getHealth(signal?: AbortSignal) {
    return apiGet<unknown>('/health', signal)
  },

  getReadiness(signal?: AbortSignal) {
    return apiGet<unknown>('/ready', signal)
  },
}
