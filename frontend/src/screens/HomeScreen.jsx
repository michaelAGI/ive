import { useEffect, useState } from 'react'
import useDraftSize from '../hooks/useDraftSize'
import { api } from '../lib/api'
import { readyAccounts } from '../lib/welcome'
import { useHomeStart } from '../components/home/HomeStartControls'
import ContinueWork from '../components/home/ContinueWork'
import { currentProjectId, projectWorkspaces } from '../lib/quickStart'
import useStore from '../state/store'
import { getLanguage } from '../lib/i18n'
import '../lib/i18n/shell'
import useExperienceMode from '../state/experienceMode'
import ChatHistory from '../components/shell/ChatHistory'
import ProjectTargetSelect from '../components/session/ProjectTargetSelect'
import { mayTakeKeyboard } from '../lib/sessionInputFocus'

// Scaffold stub: date, the composer (Enter starts a session in the current
// project or the start folder) and the recent sessions. The home agent
// replaces this with chips, "Needs you", recent sessions and projects.
export default function HomeScreen({ onPlan, onAddProject, onFindProject, onOpenPanel, onOpenSession, onReviewTask }) {
  const mode = useExperienceMode(s => s.mode)
  const provider = useExperienceMode(s => s.provider)
  const text = useExperienceMode(s => s.homeDraft)
  const setText = useExperienceMode(s => s.setHomeDraft)
  const workspaceId = useExperienceMode(s => s.workspaceId)
  const firstChat = useExperienceMode(s => s.firstChat)
  const accountId = useExperienceMode(s => s.chatAccounts[provider])
  const [accounts, setAccounts] = useState([])
  const chat = mode === 'chat'
  const guided = chat && !!firstChat
  const needsLogin = guided && (!firstChat.ready || firstChat.provider !== provider)
  const configure = () => window.dispatchEvent(new CustomEvent('open-onboarding', { detail: { step: 'agent' } }))
  const textareaRef = useDraftSize(text, chat)
  const homeStart = useHomeStart()
  useEffect(() => {
    if (!chat || (!accountId && !guided)) return
    let active = true
    api.getAccounts().then(rows => {
      if (active) setAccounts(readyAccounts(rows, provider))
    }).catch(() => { if (active) setAccounts([]) })
    return () => { active = false }
  }, [chat, provider, accountId, guided])
  useEffect(() => {
    if (guided && mayTakeKeyboard()) textareaRef.current?.focus()
  }, [firstChat, guided])
  void onPlan
  void onAddProject
  void onOpenSession
  void onReviewTask
  const today = new Date().toLocaleDateString(getLanguage() === 'de' ? 'de-DE' : 'en-GB', { weekday: 'long', day: 'numeric', month: 'long' })
  useEffect(() => {
    // New chat: the cursor goes into the message field, except on a phone,
    // where that would raise the keyboard before the user asked for it.
    const focus = () => { if (mayTakeKeyboard()) textareaRef.current?.focus() }
    window.addEventListener('ive-focus-new-chat', focus)
    return () => window.removeEventListener('ive-focus-new-chat', focus)
  }, [])

  const submit = async (e) => {
    e?.preventDefault()
    if (homeStart.busy) return
    if (needsLogin) { configure(); return }
    const submitted = text
    const state = useStore.getState()
    const chatProject = projectWorkspaces(state.workspaces, state.quickStart).some(ws => ws.id === workspaceId) ? workspaceId : null
    if (guided && workspaceId && !chatProject) {
      useStore.getState().addNotification({ type: 'error', message: 'Select your project again before sending.' })
      return
    }
    const session = await homeStart.start({ text: submitted, workspaceId: chat ? chatProject : currentProjectId(), ...(chat ? { cliType: provider, accountId } : {}) })
    if (session) {
      if (firstChat) useExperienceMode.getState().leaveFirstChat(guided ? session.id : null)
      if (useExperienceMode.getState().homeDraft === submitted) setText('')
    }
  }

  return (
    <div className={`ive-home flex-1 overflow-y-auto${chat ? ' ive-chat-home' : ''}`} data-home-screen="">
      <h1 className="sr-only">Home</h1>
      <div className="ive-home-inner">
        <p className="t-meta ive-home-date">{today}</p>
        {chat && <h2 className="ive-chat-home-heading">{guided ? 'Deine erste Session' : 'What can we work on?'}</h2>}
        <form className="x-composer ive-home-composer" onSubmit={submit}>
          <textarea
            ref={textareaRef}
            data-home-composer
            aria-label="What do you want to work on?"
            placeholder={chat ? `Message ${provider === 'codex' ? 'Codex' : 'Claude'}…` : 'What do you want to work on? Type / for commands, @ for files'}
            value={text}
            rows={2}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); submit(e) }
            }}
          />
          <div className="ive-home-composer-row">
            {chat && <>
              <div role="group" aria-label="Chat assistant" className="ive-chat-assistant">
                {['claude', 'codex'].map(id => <button key={id} type="button" aria-pressed={provider === id} disabled={homeStart.busy} onClick={() => useExperienceMode.getState().setProvider(id)}>{id === 'claude' ? 'Claude' : 'Codex'}</button>)}
              </div>
              <ProjectTargetSelect value={workspaceId} onChange={id => useExperienceMode.getState().setWorkspaceId(id)} onFindProject={onFindProject} className="ive-chat-project" label="Chat project (optional)" emptyLabel="No project" />
              {(accountId || accounts.some(a => a.cli_type === provider)) && <select className="ive-chat-project" aria-label="Chat account" value={accountId || ''} disabled={homeStart.busy}
                onChange={e => useExperienceMode.getState().setChatAccount(provider, e.target.value)}>
                <option value="">Local login</option>
                {accountId && !accounts.some(a => a.id === accountId) && <option value={accountId}>IVE account</option>}
                {accounts.filter(a => a.cli_type === provider).map(a => <option key={a.id} value={a.id}>{a.name}</option>)}
              </select>}
            </>}
            <span className="ive-header-fill" />
            <button type="submit" data-home-start className="ive-btn ive-btn--primary" disabled={homeStart.busy || (!needsLogin && !text.trim())}>
              {homeStart.busy ? 'Starting…' : needsLogin ? 'Agent einrichten' : guided ? 'Senden' : chat ? 'Send' : 'Start'}
            </button>
          </div>
        </form>
        {chat ? <><p className="ive-chat-home-hint">
          {guided ? <>{needsLogin ? 'Dein Entwurf ist gespeichert. Melde dich vor dem Senden bei deinem Agenten an.' :
            'Mit „Senden“ startest du die Session. Prüfe Rückfragen und Änderungen im Chat. Im Dev-Modus kannst du mehrere Agenten parallel im Terminal sehen.'}
            {!needsLogin && <> <button className="underline" type="button" onClick={() => useExperienceMode.getState().leaveFirstChat()}>Hinweis schließen</button></>}</>
            : 'Ask a question, work with your files, or describe a task. You can review requests and results right here.'}
        </p><ChatHistory compact /></> : <ContinueWork onAction={onOpenPanel} />}
      </div>
    </div>
  )
}
