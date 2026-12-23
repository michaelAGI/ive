import { useEffect, useState } from 'react'
import { UsagePrivacy } from '../onboarding/StartInformation'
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
    let version = 0
    const refresh = async () => {
      const current = ++version
      try {
        const next = await api.activityStatus()
        if (active && current === version) { setStatus(next); setError(false) }
      } catch {
        if (active && current === version) { setStatus(null); setError(true) }
      }
    }
    refresh()
    window.addEventListener(changed, refresh)
    window.addEventListener('focus', refresh)
    return () => {
      active = false
      window.removeEventListener(changed, refresh)
      window.removeEventListener('focus', refresh)
    }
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

// Mounted only in the local desktop workspace. This never displays a prompt.
export function ActivityReporter({ local, working }) {
  const { status } = useActivityChoice(local)
  useEffect(() => {
    if (!local || !working) return
    return watchActiveUse({ status, report: api.activityReport })
  }, [local, working, status])
  return null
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
        <UsagePrivacy />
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
