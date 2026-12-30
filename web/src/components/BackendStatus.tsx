
import { useEffect, useState } from 'react'
import { healthService } from '../services/healthService'

type Status = 'checking' | 'available' | 'unavailable'

export default function BackendStatus() {
  const [status, setStatus] = useState<Status>('checking')

  useEffect(() => {
    const controller = new AbortController()

    const timeout = window.setTimeout(() => {
      controller.abort()
      setStatus('unavailable')
    }, 10000)

    healthService.getHealth(controller.signal)
      .then(() => {
        if (!controller.signal.aborted) {
          setStatus('available')
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          setStatus('unavailable')
        }
      })
      .finally(() => {
        window.clearTimeout(timeout)
      })

    return () => {
      window.clearTimeout(timeout)
      controller.abort()
    }
  }, [])

  const messages: Record<Status, string> = {
    checking: 'Checking backend connection...',
    available: 'Backend reachable',
    unavailable: 'Backend unavailable',
  }

  return (
    <div
      className={`backend-status ${status}`}
      role="status"
    >
      <span className="status-dot" aria-hidden="true" />
      {messages[status]}
    </div>
  )
}
