import { useEffect, useRef } from 'react'
import { Bell, X } from 'lucide-react'
import useStore from '../../state/store'
import { bellNotifications, groupNotifications, unseenAttentionCount } from '../../lib/notificationPresentation'
import { INLINE_QUICKACTION_TYPES, NotificationCard, ToastBoundary } from './NotificationToast'

// The bell in the header. Notices leave the screen after a few seconds and
// wait here; the number counts the ones that still need you.
export default function NotificationBell({ className = 'ive-header-btn', size = 15 }) {
  const open = useStore((s) => s.notificationCenterOpen)
  const count = useStore((s) => unseenAttentionCount(bellNotifications(s.notifications, INLINE_QUICKACTION_TYPES)))
  const label = count ? `Notifications, ${count} waiting` : 'Notifications'
  return (
    <button type="button" data-chrome-button data-notification-bell="" className={`${className} ive-bell`}
      aria-label={label} title="Notifications" aria-expanded={open} aria-controls="ive-notification-center"
      onClick={() => useStore.getState().setNotificationCenterOpen(!open)}>
      <Bell size={size} aria-hidden="true" />
      {count > 0 && <span className="ive-bell-badge" aria-hidden="true">{count > 9 ? '9+' : count}</span>}
    </button>
  )
}

export function NotificationCenter() {
  const open = useStore((s) => s.notificationCenterOpen)
  return open ? <ToastBoundary><NotificationCenterPanel /></ToastBoundary> : null
}

function NotificationCenterPanel() {
  const notifications = useStore((s) => s.notifications)
  const sessions = useStore((s) => s.sessions)
  const panel = useRef(null)
  const groups = groupNotifications(bellNotifications(notifications, INLINE_QUICKACTION_TYPES))
  const close = (returnFocus) => {
    useStore.getState().setNotificationCenterOpen(false)
    if (returnFocus) document.querySelector('[data-notification-bell]')?.focus()
  }

  // Anything arriving while the bell is open is read right here.
  useEffect(() => { useStore.getState().setNotificationCenterOpen(true) }, [notifications])
  useEffect(() => { panel.current?.focus() }, [])
  useEffect(() => {
    const onPointer = (event) => {
      if (panel.current?.contains(event.target) || event.target.closest?.('[data-notification-bell]')) return
      close(false)
    }
    // Escape is handled by App's escape stack, before it can leave the session.
    document.addEventListener('pointerdown', onPointer, true)
    return () => document.removeEventListener('pointerdown', onPointer, true)
  }, [])

  return (
    <section ref={panel} id="ive-notification-center" className="ive-notification-region ive-notification-center"
      role="dialog" aria-label="Notifications" tabIndex={-1}>
      <header className="ive-notification-center-head">
        <h2>Notifications</h2>
        {groups.length > 0 && (
          <button type="button" className="ive-notification-center-clear"
            onClick={() => { useStore.getState().clearNotifications((n) => INLINE_QUICKACTION_TYPES.has(n.type)); panel.current?.focus() }}>
            Clear all
          </button>
        )}
        <button type="button" className="ive-notice-close" aria-label="Close notifications" onClick={() => close(true)}><X size={16} /></button>
      </header>
      {groups.length === 0
        ? <p className="ive-notification-center-empty">No notifications</p>
        : <div className="ive-notification-center-list">
          {groups.map((group) => <NotificationCard key={group.key} group={group} sessions={sessions} inBell />)}
        </div>}
    </section>
  )
}
