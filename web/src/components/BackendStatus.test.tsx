
import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import BackendStatus from './BackendStatus'
import { healthService } from '../services/healthService'

describe('BackendStatus', () => {
  it('displays a successful connection', async () => {
    vi.spyOn(healthService, 'getHealth')
      .mockResolvedValue({ status: 'ok' })

    render(<BackendStatus />)

    expect(
      await screen.findByText('Backend reachable'),
    ).toBeInTheDocument()
  })

  it('displays an unavailable backend', async () => {
    vi.spyOn(healthService, 'getHealth')
      .mockRejectedValue(new Error('Network unavailable'))

    render(<BackendStatus />)

    expect(
      await screen.findByText('Backend unavailable'),
    ).toBeInTheDocument()
  })
})
