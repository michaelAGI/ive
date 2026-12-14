import { useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { ArrowLeft, ArrowRight, Check, FolderOpen, Laptop, MessageSquare, Users, X } from 'lucide-react'
import useExperienceMode from '../../state/experienceMode'
import WelcomeColors from './WelcomeColors'
import WelcomePreview, { WelcomeCat } from './WelcomePreview'
import WelcomeAgent from './WelcomeAgent'
import useWelcomeAgent from './useWelcomeAgent'
import WelcomeProject, { useWelcomeProject } from './WelcomeProject'
import WelcomeSession, { useFirstMessage } from './WelcomeSession'
import './interactive-onboarding.css'
import './welcome-setup.css'

const ownerSteps = ['Farben', 'Agent', 'Projekt', 'Session']
const guestSteps = ['Farben', 'Zusammenarbeit']

function GuideProgress({ steps, step }) {
  return <ol className="ive-setup-progress" aria-label={`Schritt ${step + 1} von ${steps.length}`}>
    {steps.map((label, index) => <li key={label} aria-current={index === step ? 'step' : undefined}
      className={index < step ? 'complete' : ''}>
      <span>{index < step ? <Check size={12} strokeWidth={2.8} /> : index + 1}</span>{label}
    </li>)}
  </ol>
}

function SharedProject() {
  return <ol className="ive-welcome-steps">
    {[
      [FolderOpen, 'Projekt ansehen', 'Öffne einen Ordner, der mit dir geteilt wurde.'],
      [MessageSquare, 'Session öffnen', 'Jede Session hat ihren eigenen Chat. Lies nach, welche Aufgabe der Agent bearbeitet und was er geändert hat.'],
      [Users, 'Zusammenarbeiten', 'Was du schreiben oder bearbeiten kannst, hängt von deiner Freigabe ab.'],
    ].map(([Icon, title, copy]) => <li key={title}>
      <Icon size={20} aria-hidden="true" /><div><h2>{title}</h2><p>{copy}</p></div>
    </li>)}
  </ol>
}

export default function InteractiveOnboarding({ profile, startAtAgent, onFinish, onNavigate }) {
  const panel = useRef(null)
  const primary = useRef(null)
  const retry = useRef(null)
  const busy = useRef(false)
  const owner = profile.owner
  const reconnect = owner && startAtAgent
  const [step, setStep] = useState(reconnect ? 1 : 0)
  const [saving, setSaving] = useState(false)
  const [failed, setFailed] = useState(null)
  const [original] = useState(() => useExperienceMode.getState().homeDraft)
  const [project, setProject] = useState(null)
  const agent = useWelcomeAgent(owner && step === 1)
  const picker = useWelcomeProject(owner && step === 2, agent.ready)
  const messageFor = useFirstMessage(original)
  const message = project && messageFor(project)
  const locked = saving || picker.busy
  const steps = owner ? ownerSteps : guestSteps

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
    const dialog = panel.current
    dialog.scrollTop = 0
    const target = step || dialog.scrollHeight > dialog.clientHeight ? dialog : primary.current
    target.focus({ preventScroll: true })
  }, [step])

  useLayoutEffect(() => {
    if (failed) retry.current?.focus()
  }, [failed])

  const go = next => {
    setFailed(null)
    setStep(next)
  }

  const finish = async (destination = null, detail = {}, localOnly = false) => {
    if (busy.current || locked) return
    busy.current = true
    setSaving(true)
    setFailed(null)
    try {
      await onFinish({ name: profile.name || '', skip: !destination, localOnly })
    } catch {
      setFailed({ destination, detail })
      return
    } finally {
      busy.current = false
      setSaving(false)
    }
    if (destination) onNavigate(destination, detail)
  }

  const next = async () => {
    if (locked) return
    if (!step) return go(1)
    if (!owner) return finish('home')
    if (reconnect) {
      if (!agent.ready) return finish()
      return finish('first-chat', {
        provider: agent.cli, accountId: agent.accountId, ready: true,
        workspaceId: useExperienceMode.getState().workspaceId, text: original,
      })
    }
    if (step === 1) return go(2)
    if (step === 2) {
      const confirmed = await picker.confirm()
      if (confirmed) { setProject(confirmed); go(3) }
      return
    }
    return finish('first-chat', {
      provider: agent.cli, accountId: agent.accountId, ready: agent.ready,
      workspaceId: project.id, text: message.text,
    })
  }

  const handleKeyDown = event => {
    event.stopPropagation()
    if (event.key === 'Escape') {
      event.preventDefault()
      finish()
    }
    if (event.key !== 'Tab') return
    // Include just the active radio in each group and the controls of open
    // disclosures. Safari otherwise skips buttons in its default Tab cycle.
    const items = [...panel.current.querySelectorAll(
      'button:enabled, a[href], summary, textarea:enabled, select:enabled, input:enabled:not([type="radio"]), input[type="radio"]:checked:enabled',
    )].filter(item => item.getClientRects().length)
    event.preventDefault()
    if (!items.length) return
    const index = items.indexOf(document.activeElement)
    const target = index < 0 ? (event.shiftKey ? items.length - 1 : 0)
      : (index + (event.shiftKey ? -1 : 1) + items.length) % items.length
    items[target].focus()
  }

  const greeting = profile.name?.trim() ? `Hallo, ${profile.name.trim()}!` : 'Schön, dass du da bist!'
  const [title, description] = !owner && step ? ['Gemeinsam loslegen', 'Hier findest du deine geteilten Projekte und Chats.'] : [
    ['Willkommen bei IVE', owner ? 'Wir richten deinen ersten KI-Chat zum Coden ein. Welche Farben passen zu dir?' : 'Welche Farben passen zu dir? Probier’s aus.'],
    ['Wer soll mit dir coden?', 'Claude und Codex sind KI-Agenten. Du beschreibst eine Idee, dein Agent schreibt und testet den Code für dich.'],
    ['Wo möchtest du anfangen?', 'Ein Projekt ist ein Ordner auf deinem Computer. Hier arbeitet dein Agent mit deinen Dateien.'],
    ['Deine erste Session', 'Eine Session ist ein Chat zu einer Aufgabe. Du kannst ihn später fortsetzen oder für die nächste Idee eine neue Session öffnen.'],
  ][step]
  const trial = owner && step === 1 && !agent.ready
  const action = reconnect ? 'Zurück zum Chat' : !step ? 'Weiter' : !owner ? 'Zur Übersicht' : step === 1 ? (agent.ready ? 'Weiter' : 'Erst ausprobieren')
    : step === 2 ? picker.action : agent.ready ? 'Zum Chat' : 'Als Entwurf öffnen'
  const disabled = locked || (owner && step === 1 && (agent.checking || agent.login?.phase === 'opening'))
    || (step === 2 && picker.disabled) || (step === 3 && !message?.text.trim())

  return createPortal(
    <div className="ive-welcome-backdrop" lang="de" data-ive-onboarding onKeyDown={handleKeyDown}>
      <section ref={panel} className="ive-welcome" role="dialog" aria-modal="true" tabIndex={-1}
        data-guide-step={step} aria-labelledby="ive-welcome-title" aria-describedby="ive-welcome-description" aria-busy={locked}>
        <button type="button" className="ive-welcome-close" aria-label="Einführung schließen" disabled={locked} onClick={() => finish()}><X size={18}/></button>
        {reconnect ? <div className="ive-setup-progress">Anmeldung für deinen Entwurf</div> : <GuideProgress step={step} steps={steps} />}
        <div key={step} className="ive-guide-page">
          {!step && <WelcomePreview message={greeting} />}
          <header className="ive-welcome-heading" aria-live="polite">
            {!!step && <WelcomeCat />}
            <h1 id="ive-welcome-title">{title}</h1>
            <p id="ive-welcome-description">{description}</p>
          </header>
          {step === 0 && <WelcomeColors disabled={locked} />}
          <fieldset className="ive-setup-content" disabled={locked}>
            {step === 1 && (owner ? <WelcomeAgent agent={agent} onAccounts={() => finish('accounts')} /> : <SharedProject />)}
            {step === 2 && <WelcomeProject project={picker} />}
            {step === 3 && <WelcomeSession agent={agent} project={project} message={message} original={original} onAgent={() => go(1)} />}
          </fieldset>
        </div>
        {failed && <div className="ive-welcome-error" role="alert">
          <p>Die Einführung konnte nicht als gelesen gespeichert werden.</p>
          <div><button ref={retry} type="button" disabled={locked} onClick={() => finish(failed.destination, failed.detail)}>Erneut versuchen</button>
          <button type="button" disabled={locked} onClick={() => finish(failed.destination, failed.detail, true)}>Ohne Speichern fortfahren</button></div>
        </div>}
        <footer className="ive-welcome-footer">
          {reconnect ? <span>Dein Entwurf bleibt erhalten.</span> : step ? <button type="button" className="ive-welcome-back" disabled={locked} onClick={() => go(step - 1)}>
            <ArrowLeft size={16}/>Zurück
          </button> : <span>Du kannst die Farben jederzeit ändern.</span>}
          <button ref={primary} type="button" className={'ive-welcome-primary' + (trial ? ' is-trial' : '')} disabled={disabled} onClick={next}>
            {locked ? 'Einen Moment …' : action}<ArrowRight size={16} />
          </button>
        </footer>
        {step === 2 && <button type="button" className="ive-setup-link ive-power-link" disabled={locked}
          onClick={() => finish('mac-power')}><Laptop size={14} />Deckel-zu-Modus</button>}
      </section>
    </div>, document.body,
  )
}
