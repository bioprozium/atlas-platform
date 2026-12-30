
import { describe, expect, it, vi } from 'vitest'
import { apiGet, ApiError } from './apiClient'
import { config } from '../app/config'

describe('apiGet', () => {
  it('returns a successful JSON response', async () => {
    const data = { status: 'ok' }

    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify(data), {
        status: 200,
        headers: {
          'Content-Type': 'application/json',
        },
      }),
    )

    vi.stubGlobal('fetch', fetchMock)

    await expect(apiGet('/health')).resolves.toEqual(data)

    expect(fetchMock).toHaveBeenCalledWith(
      `${config.apiBaseUrl}/health`,
      expect.objectContaining({
        method: 'GET',
      }),
    )
  })

  it('throws ApiError for an unsuccessful response', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        new Response(null, { status: 503 }),
      ),
    )

    await expect(apiGet('/ready')).rejects.toBeInstanceOf(ApiError)
  })

  it('handles network failures', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockRejectedValue(
        new TypeError('Network unavailable'),
      ),
    )

    await expect(apiGet('/health')).rejects.toThrow(
      'Network unavailable',
    )
  })
})
