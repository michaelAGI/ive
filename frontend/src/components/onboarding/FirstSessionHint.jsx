import useExperienceMode from '../../state/experienceMode'
import { WelcomeCat } from './WelcomePreview'

export default function FirstSessionHint({ sessionId }) {
  const visible = useExperienceMode(s => s.firstSessionId === sessionId && s.mode === 'chat')
  if (!visible || !sessionId) return null
  return <aside className="ive-first-session" aria-label="Deine erste Session" lang="de">
    <WelcomeCat />
    <p><strong>Dein erster Chat läuft.</strong> Frag hier weiter, zum Beispiel „Wie teste ich das?“
      Unter „Recent chats“ findest du die Session wieder. Mit „New chat“ beginnst du eine neue Aufgabe.</p>
    <button type="button" onClick={useExperienceMode.getState().dismissFirstSession}>Verstanden</button>
  </aside>
}
