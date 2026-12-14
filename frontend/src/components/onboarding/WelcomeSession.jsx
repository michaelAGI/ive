import { useState } from 'react'
import { ArrowUpRight, FileCode2, FolderOpen, Gamepad2, Globe, PencilLine, Sparkles, Star } from 'lucide-react'
import { promptFor, STARTERS } from '../../lib/welcome'
import useDraftSize from '../../hooks/useDraftSize'
import ProviderLogo from '../ui/ProviderLogo'
import { WelcomeCat } from './WelcomePreview'

const icons = { site: Globe, game: Gamepad2, learn: FileCode2, own: PencilLine }

function Example({ topic, project }) {
  if (topic === 'own') return null
  return <div className={'ive-task-art is-' + topic} key={topic} aria-hidden="true">
    <small>Beispiel</small>
    {topic === 'site' && <>
      <div className="ive-site-copy"><b>Hi, ich bin Mika.</b><span>Meine Projekte <ArrowUpRight size={12}/></span></div>
      <div className="ive-site-sun" /><div className="ive-site-mountains" />
    </>}
    {topic === 'game' && <>
      <div className="ive-game-score"><Star size={15} fill="currentColor" /> 03</div>
      <WelcomeCat /><Star size={21} /><Star size={14} /><Star size={18} />
    </>}
    {topic === 'learn' && <>
      <div className="ive-example-code">
        <span><FileCode2 size={15}/> {project.existing ? 'README.md' : 'button.js'}</span>
        <code>{project.existing ? 'npm run dev' : "button.onclick = () => …"}</code>
      </div>
      <div className="ive-example-answer">{project.existing ? 'Startet die lokale Vorschau.' : 'Das passiert beim Klicken.'}</div>
    </>}
  </div>
}

export function useFirstMessage(draft) {
  const [picked, setPicked] = useState(null)
  const [edits, setEdits] = useState({ own: draft })
  function forProject(project) {
    const topic = picked || (draft ? 'own' : project.existing || !project.id ? 'learn' : 'site')
    const key = topic === 'learn' && project.existing ? 'repo' : topic
    const text = edits[key] ?? promptFor(topic, project.existing)
    return {
      topic, text, pick: setPicked,
      edit(value) { setEdits(previous => ({ ...previous, [key]: value })) },
    }
  }
  return forProject
}

export default function WelcomeSession({ agent, project, message, original, onAgent }) {
  const field = useDraftSize(message.text)
  return <div className="ive-setup-body">
    <div className="ive-task-options" role="group" aria-label="Idee für die erste Nachricht">
      {Object.entries(STARTERS).map(([id, { label }]) => {
        const Icon = icons[id]
        return <button type="button" key={id} aria-pressed={message.topic === id} onClick={() => message.pick(id)}>
          <Icon size={15} />{id === 'own' && original ? 'Dein Entwurf' : label}
        </button>
      })}
    </div>
    <div className="ive-task-draft">
      <Example topic={message.topic} project={project} />
      <label>
        <span className="sr-only">Deine erste Nachricht</span>
        <textarea ref={field} value={message.text} rows={3} onChange={event => message.edit(event.target.value)}
          placeholder="Was möchtest du programmieren? Beschreibe deine Idee in deinen Worten." />
      </label>
      <div className="ive-task-meta">
        <button type="button" onClick={onAgent} title="Agent und Anmeldung ändern">
          <ProviderLogo provider={agent.cli} />{agent.tool.name}
        </button>
        <span title={project.path}><FolderOpen size={14}/>{project.name}</span>
      </div>
    </div>
    <p className="ive-task-note"><Sparkles size={15} />
      <span>{agent.ready ? 'Passe die Nachricht an. Erst mit „Senden“ im Chat startet dein Agent.' :
        <>Du kannst die Idee als Entwurf mitnehmen. <button className="ive-setup-link" type="button" onClick={onAgent}>Jetzt anmelden</button></>}</span>
    </p>
    {original && message.text !== original && <p className="ive-draft-warning" role="status">Beim Übernehmen ersetzt du deinen bisherigen Chat-Entwurf.</p>}
  </div>
}
