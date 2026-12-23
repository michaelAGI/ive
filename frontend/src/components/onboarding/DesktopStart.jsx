import { useEffect, useRef, useState } from 'react'
import { Globe } from 'lucide-react'
import { api } from '../../lib/api'
import { getLanguage, loadLanguageSetting, setLanguage, useT } from '../../lib/i18n'
import useStore from '../../state/store'
import IveMark from '../ui/IveMark'
import { LicenseText, UsagePrivacy } from './StartInformation'

const terms = 'Apache-2.0'

// Mount the workspace, its keyboard handlers and onboarding only after this step.
export default function DesktopStart({ children }) {
  const t = useT()
  const [ready, setReady] = useState(false)
  const [status, setStatus] = useState(null)
  const [error, setError] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const [saving, setSaving] = useState(false)
  const [localOnly, setLocalOnly] = useState(false)
  const [activeDays, setActiveDays] = useState(false)
  const savingNow = useRef(false)

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    // Older system WebViews support AbortController but lack AbortSignal.any.
    const deadline = setTimeout(() => {
      controller.abort()
      setError(true)
    }, 8000)
    async function check() {
      setError(false)
      const language = loadLanguageSetting()
      const auth = await api.whoami(signal)
      if (controller.signal.aborted) return
      useStore.setState({ currentAuth: auth })
      // A paired device or guest cannot read or change the owner's decision.
      if (auth?.is_local_owner !== true) { setReady(true); return }
      const current = await api.activityStatus(signal)
      if (controller.signal.aborted) return
      if (current?.terms === terms) { setReady(true); return }
      if (current?.terms !== null || !['on', 'off', 'ask'].includes(current.choice)) throw new Error()
      // Honor an existing language without letting a settings outage block first use.
      await Promise.race([language, new Promise(resolve => setTimeout(resolve, 350))])
      if (!controller.signal.aborted) setStatus(current)
    }
    check().catch(() => { if (!signal.aborted) setError(true) }).finally(() => clearTimeout(deadline))
    return () => {
      clearTimeout(deadline)
      controller.abort()
    }
  }, [attempt])

  // Another local window may have completed the one-time step. Verify locally
  // on focus, including after a lost response. Never trust a browser flag.
  useEffect(() => {
    if (!status || ready) return
    const controller = new AbortController()
    const recheck = async () => {
      if (document.hidden || savingNow.current) return
      try {
        const current = await api.activityStatus(controller.signal)
        if (!controller.signal.aborted && current?.terms === terms) setReady(true)
      } catch { /* The user can retry in this window. */ }
    }
    window.addEventListener('focus', recheck)
    document.addEventListener('visibilitychange', recheck)
    return () => {
      controller.abort()
      window.removeEventListener('focus', recheck)
      document.removeEventListener('visibilitychange', recheck)
    }
  }, [status, ready])

  async function accept() {
    if (savingNow.current) return
    savingNow.current = true
    setSaving(true)
    setError(false)
    try {
      const choice = ask ? (activeDays && !localOnly ? 'on' : 'off') : 'keep'
      const result = await api.acceptTerms(terms, choice, ask && !localOnly)
      if (result?.terms !== terms) throw new Error()
      setReady(true)
    } catch { setError(true) }
    finally { setSaving(false); savingNow.current = false }
  }

  if (ready) return children
  const language = getLanguage()
  const ask = status?.choice === 'ask' && !status.locked
  if (!status && !error) return <div className="ive-start-wait" role="status" aria-label={t('activity.loading')} />
  return (
    <main className="ive-start" lang={language} aria-labelledby="ive-start-title">
      <section className="ive-start-sheet" data-desktop-start="">
        <div className="ive-start-top">
          <IveMark size={60} />
          <button type="button" className="ive-start-language" disabled={saving}
            onClick={() => setLanguage(language === 'de' ? 'en' : 'de')}>
            <Globe size={14} aria-hidden="true" /><span lang={language === 'de' ? 'en' : 'de'}>
              {language === 'de' ? 'English' : 'Deutsch'}
            </span>
          </button>
        </div>
        <h1 id="ive-start-title">{t('activity.start')}</h1>
        {status && <>
          <p>{t('activity.accept')}</p>
          <LicenseText />
          <div className="ive-start-count">
            {ask ? <>
              <p id="ive-confirm-info">{t(localOnly ? 'activity.localInfo' : 'activity.confirmInfo')}</p>
              <label className="ive-start-option">
                <input type="checkbox" data-local-confirmation="" checked={localOnly} disabled={saving}
                  aria-describedby="ive-confirm-info" onChange={event => {
                    setLocalOnly(event.target.checked)
                    if (event.target.checked) setActiveDays(false)
                  }} />
                <span>{t('activity.localOnly')}</span>
              </label>
              <label className="ive-start-option">
                <input type="checkbox" data-enable-activity="" checked={activeDays} disabled={localOnly || saving}
                  aria-describedby="ive-active-explain" onChange={event => setActiveDays(event.target.checked)} />
                <span>{t('activity.enableDays')}</span>
              </label>
              <p id="ive-active-explain">{t('activity.explain')}</p>
            </> : <>
              <h2>{t('activity.statistics')}</h2>
              <p>{t(status.locked ? 'activity.locked' :
                status.choice === 'on' ? 'activity.keepOn' : 'activity.keepOff')}</p>
            </>}
            <UsagePrivacy />
          </div>
        </>}
        {error && <p role="alert">{t(status ? 'activity.saveError' : 'activity.loadError')}</p>}
        <div className="ive-start-actions" aria-busy={saving}>
          {!status ? <button type="button" onClick={() => setAttempt(n => n + 1)}>{t('activity.retry')}</button>
            : <button type="button" disabled={saving} onClick={accept}
                aria-describedby={ask ? 'ive-confirm-info' : undefined}>
                {t(ask && !localOnly ? 'activity.sendAndStart' : 'activity.start_keep')}
              </button>}
        </div>
      </section>
    </main>
  )
}
