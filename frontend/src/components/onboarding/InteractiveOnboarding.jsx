import { useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { ArrowLeft, ArrowRight, FolderOpen, MessageSquare, Bot, Laptop, X } from 'lucide-react'
import WelcomeColors from './WelcomeColors'
import WelcomePreview from './WelcomePreview'
import './interactive-onboarding.css'

// The first launch explains the first task, without creating practice sessions,
// sending prompts, or requiring a tour through advanced features.
export default function InteractiveOnboarding({ profile, onFinish, onNavigate }) {
  const panel = useRef(null)
  const primary = useRef(null)
  const retry = useRef(null)
  const busy = useRef(false)
  const [setup, setSetup] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState(false)
  const [pendingAction, setPendingAction] = useState(null)
  const owner = profile.owner

  useLayoutEffect(() => {
    const previous = document.activeElement
    const shell = document.querySelector('.x-app-shell')
    const wasInert = shell?.inert
    if (shell) shell.inert = true
    return () => {
      if (shell) shell.inert = wasInert
      if (previous?.isConnected) previous.focus()
    }
  }, [])

  useLayoutEffect(() => {
    // Keep the start of each step visible in short windows.
    const dialog = panel.current
    dialog.scrollTop = 0
    const target = dialog.scrollHeight > dialog.clientHeight ? dialog : primary.current
    target.focus({ preventScroll: true })
  }, [setup])

  useLayoutEffect(() => {
    if (error) retry.current?.focus()
  }, [error])

  const showSetup = (next) => {
    setError(false)
    setSetup(next)
  }

  const finish = async (destination = null, localOnly = false) => {
    if (busy.current) return
    busy.current = true
    setSaving(true)
    setError(false)
    setPendingAction(destination)
    try {
      await onFinish({ name: profile.name || '', skip: !destination, localOnly })
      if (destination) onNavigate(destination)
    } catch {
      setError(true)
    } finally {
      busy.current = false
      setSaving(false)
    }
  }

  const handleKeyDown = (event) => {
    event.stopPropagation()
    if (event.key === 'Escape') {
      event.preventDefault()
      finish()
    }
    if (event.key !== 'Tab') return
    const items = [...panel.current.querySelectorAll(
      'button:enabled, input[type="radio"]:checked:enabled, input[type="color"]:enabled',
    )]
      .filter((item) => item.getClientRects().length)
    if (!items.length) { event.preventDefault(); return }
    // Safari's default Tab policy skips buttons. Own the full cycle so the
    // same controls stay reachable in the Mac WebView and other browsers.
    event.preventDefault()
    const index = items.indexOf(document.activeElement)
    const next = index < 0 ? (event.shiftKey ? items.length - 1 : 0)
      : (index + (event.shiftKey ? -1 : 1) + items.length) % items.length
    items[next].focus()
  }

  const greeting = profile.name?.trim() ? `Hallo, ${profile.name.trim()}!` : 'Schön, dass du da bist!'
  const steps = owner ? [
    [FolderOpen, 'Projekt öffnen', 'Wähle deinen Projektordner aus.'],
    [Bot, 'KI wählen', 'Nutze Claude oder Codex mit deinem eigenen Konto.', 'accounts', 'KI einrichten'],
    [MessageSquare, 'Frag einfach drauflos', 'Lass dir eine Datei erklären oder beschreibe deine Idee.'],
    [Laptop, 'Unterwegs weiterarbeiten', 'Wenn du magst, bleibt dein Mac zugeklappt wach. So erreichst du deine Terminals auch vom iPhone.', 'mac-power', 'Deckel-zu-Modus'],
  ] : [
    [FolderOpen, 'Projekt ansehen', 'Öffne ein Projekt, das mit dir geteilt wurde.'],
    [MessageSquare, 'Dialog öffnen', 'Lies die Unterhaltung und sieh, woran die KI arbeitet.'],
    [Bot, 'Zusammenarbeiten', 'Was du bearbeiten kannst, hängt von deinem freigegebenen Zugang ab.'],
  ]

  return createPortal(
    <div className="ive-welcome-backdrop" lang="de" data-ive-onboarding onKeyDown={handleKeyDown}>
      <section ref={panel} className="ive-welcome" role="dialog" aria-modal="true" tabIndex={-1}
        aria-labelledby="ive-welcome-title" aria-describedby="ive-welcome-description" aria-busy={saving}>
        <button type="button" className="ive-welcome-close" aria-label="Einführung schließen" disabled={saving} onClick={() => finish()}><X size={18} /></button>
        <WelcomePreview message={setup ? (owner ? 'Erkläre mir dieses Projekt.' : 'Was gibt’s Neues?') : greeting} />
        <header className="ive-welcome-heading" aria-live="polite">
          <h1 id="ive-welcome-title">{setup ? (owner ? 'Dein erster Chat' : 'Gemeinsam loslegen') : 'Willkommen bei IVE'}</h1>
          <p id="ive-welcome-description">{setup
            ? (owner ? 'Ein Ordner und eine Frage reichen für den Anfang.' : 'Hier findest du deine geteilten Projekte und Chats.')
            : 'Welche Farben passen zu dir? Probier’s aus.'}</p>
        </header>
        {!setup ? <WelcomeColors disabled={saving} /> : <ol className="ive-welcome-steps">
          {steps.map(([Icon, title, description, destination, action]) => <li key={title}>
            <Icon size={20} strokeWidth={1.5} aria-hidden="true" />
            <div>
              <h2>{title}</h2>
              <p>{description}</p>
              {destination && <button type="button" disabled={saving} onClick={() => finish(destination)}>
                {action}<ArrowRight size={13} aria-hidden="true" />
              </button>}
            </div>
          </li>)}
        </ol>}
        {error && <div className="ive-welcome-error" role="alert">
          <p>Die Einführung konnte nicht als gelesen gespeichert werden.</p>
          <div><button ref={retry} type="button" disabled={saving} onClick={() => finish(pendingAction)}>Erneut versuchen</button>
          <button type="button" disabled={saving} onClick={() => finish(pendingAction, true)}>Ohne Speichern fortfahren</button></div>
        </div>}
        <footer className="ive-welcome-footer">
          {setup ? <button type="button" className="ive-welcome-back" disabled={saving} onClick={() => showSetup(false)}>
            <ArrowLeft size={16} aria-hidden="true" />Zurück
          </button> : <span>Du kannst die Farben jederzeit ändern.</span>}
          <button ref={primary} type="button" className="ive-welcome-primary" disabled={saving}
            onClick={() => setup ? finish(owner ? 'project' : 'home') : showSetup(true)}>
            {saving ? 'Einen Moment …' : !setup ? 'Weiter' : owner ? 'Projekt öffnen' : 'Zur Übersicht'}<ArrowRight size={16} aria-hidden="true" />
          </button>
        </footer>
        <div className="ive-welcome-progress" role="img" aria-label={setup ? 'Schritt 2 von 2' : 'Schritt 1 von 2'}>
          <span className={!setup ? 'active' : ''} /><span className={setup ? 'active' : ''} />
        </div>
      </section>
    </div>, document.body,
  )
}
