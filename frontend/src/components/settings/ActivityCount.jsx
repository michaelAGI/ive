import { useEffect, useState } from 'react'
import { ChartNoAxesColumn } from 'lucide-react'
import { Button } from '../ui'
import { api } from '../../lib/api'
import { watchActiveUse } from '../../lib/activeUse'
import { useT } from '../../lib/i18n'
import '../../lib/i18n/shell'
import useStore from '../../state/store'

const changed = 'ive-activity-choice'

function useActivityChoice(local) {
  const [status, setStatus] = useState(null)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState(false)
  useEffect(() => {
    if (!local) { setStatus(null); return }
    let active = true
    const refresh = () => api.activityStatus().then(s => {
      if (active) { setStatus(s); setError(false) }
    }).catch(() => { if (active) setError(true) })
    refresh()
    window.addEventListener(changed, refresh)
    return () => { active = false; window.removeEventListener(changed, refresh) }
  }, [local])

  async function save(choice) {
    setSaving(true)
    try {
      const next = await api.activityChoice(choice)
      if (next?.choice !== choice) throw new Error()
      setStatus(next)
      setError(false)
      window.dispatchEvent(new Event(changed))
      return true
    } catch { setError(true); return false }
    finally { setSaving(false) }
  }
  return { status, save, saving, error }
}

export function ActivityNotice({ local, working }) {
  const t = useT()
  const { status, save, saving, error } = useActivityChoice(local)
  const [visible, setVisible] = useState(false)
  useEffect(() => {
    if (!local || !working) { setVisible(false); return }
    let active = true
    const unwatch = watchActiveUse({
      status,
      canOffer: () => !Array.from(document.querySelectorAll(
        '[role="dialog"], [aria-modal="true"], [data-needs-you-card], [data-prompt-menu], .ive-toasts',
      )).some(el => el.getClientRects().length),
      offer: async () => {
        const next = await api.activityOffer()
        if (active && next?.offered && document.hasFocus() && document.visibilityState === 'visible') setVisible(true)
        if (active) window.dispatchEvent(new Event(changed))
        return next
      },
      report: api.activityReport,
    })
    return () => { active = false; unwatch?.() }
  }, [local, working, status])
  if (!visible || !local || !working) return null
  const answer = async choice => { if (await save(choice)) setVisible(false) }
  return (
    <aside className="ive-notification-region ive-activity-notice" aria-labelledby="ive-activity-question">
      <div className="ive-notification-shell">
        <div className="ive-notice">
          <div className="ive-notice-heading">
            <ChartNoAxesColumn size={18} aria-hidden="true" />
            <h2 id="ive-activity-question">{t('activity.question')}</h2>
          </div>
          <p className="mt-2 text-x-ink-secondary">{t('activity.description')}</p>
          <p className="mt-1 text-x-muted">{t('activity.control')}</p>
          {error && <p role="alert">{t('activity.error')}</p>}
          <div className="mt-3 flex flex-wrap justify-end gap-2">
            <Button disabled={saving} onClick={() => answer('off')}>{t('activity.decline')}</Button>
            <Button disabled={saving} onClick={() => answer('on')}>{t('activity.allow')}</Button>
          </div>
        </div>
      </div>
    </aside>
  )
}

export function ActivitySettings() {
  const t = useT()
  const local = useStore(s => s.currentAuth?.is_local_owner === true)
  const { status, save, saving, error } = useActivityChoice(local)
  if (!local || (!status && !error)) return null
  const on = status?.choice === 'on'
  return (
    <section className="flex items-start gap-4 border-b border-x-line pb-5" data-activity-setting>
      <div className="min-w-0 flex-1">
        <h3 className="text-sm font-semibold text-x-ink">{t('activity.title')}</h3>
        <p id="ive-activity-details" className="mt-1 text-xs leading-relaxed text-x-ink-secondary">{t('activity.description')}</p>
        <p className="mt-1 text-xs leading-relaxed text-x-muted">{t('activity.privacy')}</p>
        {status?.locked && <p className="mt-1 text-xs text-x-muted">{t('activity.locked')}</p>}
        {error && <p className="mt-1 text-xs text-x-danger" role="alert">{t('activity.error')}</p>}
      </div>
      <Button role="switch" aria-checked={on} aria-label={t('activity.title')} aria-describedby="ive-activity-details"
        size="sm" shape="card" className="min-w-[70px] shrink-0" selected={on}
        disabled={saving || !status || status.locked} onClick={() => save(on ? 'off' : 'on')}>
        {t(on ? 'activity.on' : 'activity.off')}
      </Button>
    </section>
  )
}
