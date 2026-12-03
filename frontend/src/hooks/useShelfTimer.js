import { useEffect, useRef } from 'react'
import useStore from '../state/store'
import { notificationDuration } from '../lib/notificationPresentation'

// Moves notices from the screen to the bell once their time is up. The
// countdown restarts while the pointer or focus is on the notice, or while
// its details are open, so nothing disappears while you read it.
export function useShelfTimer(notices, running) {
  const ids = useRef([])
  ids.current = notices.map((n) => n.id)
  const key = ids.current.join('\n')
  const duration = Math.max(...notices.map(notificationDuration))
  useEffect(() => {
    if (!running || !key) return undefined
    const timer = setTimeout(() => {
      const store = useStore.getState()
      for (const id of ids.current) store.shelveNotification(id)
    }, duration)
    return () => clearTimeout(timer)
  }, [key, duration, running])
}
