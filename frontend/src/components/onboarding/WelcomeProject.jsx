import { useEffect, useRef, useState } from 'react'
import { FolderOpen, FolderPlus, MessageCircle, RotateCw } from 'lucide-react'
import useStore from '../../state/store'
import useExperienceMode from '../../state/experienceMode'
import { api } from '../../lib/api'
import { connectProject } from '../../lib/taskFlow'
import { currentProjectId, loadQuickStart, projectWorkspaces, shortenHome } from '../../lib/quickStart'
import { projectPath } from '../../lib/welcome'

export function useWelcomeProject(active, ready) {
  const workspaces = useStore(s => s.workspaces)
  const quick = useStore(s => s.quickStart)
  const projects = projectWorkspaces(workspaces, quick)
  const [picked, setPicked] = useState(null)
  const [mode, setMode] = useState(null)
  const [name, setName] = useState('mein-erstes-projekt')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [rootError, setRootError] = useState(false)
  const lock = useRef(false)
  const root = quick?.root
  const path = projectPath(root, name)

  function reload() {
    setRootError(false)
    return loadQuickStart().catch(() => setRootError(true))
  }
  useEffect(() => {
    if (!active) return
    if (!root) reload()
    if (mode) return
    const state = useExperienceMode.getState()
    const previous = state.mode === 'chat' ? state.workspaceId : currentProjectId()
    const project = projects.find(w => w.id === previous)
    if (project) setPicked(project)
    setMode(project ? 'existing' : ready ? 'new' : 'quick')
  }, [active, mode, ready, root, workspaces])

  function choose(next) {
    setError('')
    setMode(next)
  }
  function select(project) {
    setPicked(project)
    choose('existing')
  }
  async function browse() {
    if (lock.current) return
    setError('')
    lock.current = true
    setBusy(true)
    try {
      const result = await api.browseFolder()
      if (result?.path) {
        const path = result.path
        if (path === root) choose('quick')
        else select(projects.find(ws => ws.path === path) || { path, name: path.split('/').filter(Boolean).at(-1) })
      }
    } catch (e) {
      if (e.message !== 'cancelled') setError('Der Ordnerdialog konnte nicht geöffnet werden. Öffne IVE direkt auf deinem Computer.')
    } finally { lock.current = false; setBusy(false) }
  }
  async function confirm() {
    if (lock.current) return null
    if (mode === 'quick') return { id: null, name: 'Ohne Projekt', path: root, existing: false }
    if (mode === 'existing' && !picked) { await browse(); return null }
    if (mode === 'new' && !path) {
      setError('Gib einen Ordnernamen ohne Schrägstrich und ohne Punkt am Anfang ein.')
      return null
    }
    lock.current = true
    setBusy(true)
    setError('')
    try {
      if (mode === 'existing' && picked.id && !projects.some(p => p.id === picked.id)) {
        setError('Dieses Projekt ist nicht mehr verbunden. Wähle den Ordner erneut.')
        return null
      }
      const { workspace } = await connectProject(mode === 'new' ? { path } : { path: picked.path, workspace_id: picked.id }, { newFolder: mode === 'new' })
      const result = { ...workspace, existing: mode === 'existing' && picked.existing !== false }
      select(result)
      return result
    } catch (err) {
      if (err.status === 409 && mode === 'new') setError('Diesen Ordner gibt es bereits. Wähle einen neuen Namen oder öffne den vorhandenen Ordner.')
      else setError('IVE konnte den Ordner nicht öffnen. Prüfe den Namen und die Zugriffsrechte oder wähle einen anderen Ordner.')
      return null
    } finally { lock.current = false; setBusy(false) }
  }
  const action = mode === 'new' ? 'Ordner anlegen' : mode === 'existing' && !picked?.id
    ? (picked ? 'Projekt verbinden' : 'Ordner wählen') : 'Weiter'
  return { root, projects, mode, choose, picked, select, name, setName, path, browse, busy,
    error, setError, reload, rootError, confirm, action, disabled: mode === 'new' && !root }
}

export default function WelcomeProject({ project }) {
  const { mode, projects, picked, root } = project
  const target = mode === 'new' ? project.path : mode === 'existing' ? picked?.path : root
  return <div className="ive-setup-body">
    <div className="ive-project-options" role="group" aria-label="Projekt wählen">
      {[
        ['new', FolderPlus, 'Neu anfangen'],
        ['existing', FolderOpen, 'Ordner öffnen'],
        ['quick', MessageCircle, 'Ohne Projekt'],
      ].map(([value, Icon, label]) => (
        <button type="button" key={value} aria-pressed={mode === value} onClick={() => project.choose(value)}>
          <Icon size={22} strokeWidth={1.7} />{label}
        </button>
      ))}
    </div>
    <div key={mode} className="ive-project-panel">
      {mode === 'new' && <>
        <label className="ive-setup-field">Name für deinen neuen Ordner
          <input type="text" maxLength={76} value={project.name} spellCheck={false} autoComplete="off"
            onChange={event => { project.setName(event.target.value); project.setError('') }} />
        </label>
        <p>IVE legt einen leeren Ordner für deinen Code an.</p>
      </>}
      {mode === 'existing' && <>
        {projects.length > 0 && <label className="ive-setup-field">Deine Projekte
          <select value={picked?.id || ''} onChange={event => project.select(projects.find(p => p.id === event.target.value) || null)}>
            <option value="">{picked && !picked.id ? picked.name : 'Projekt auswählen'}</option>
            {projects.map(ws => <option value={ws.id} key={ws.id}>{ws.name}</option>)}
          </select>
        </label>}
        <button type="button" className="ive-setup-link" onClick={project.browse}>
          <FolderOpen size={16}/>{picked ? 'Anderen Ordner wählen' : 'Auf dem Computer suchen'}
        </button>
        <p>Öffne nur Projekte, denen du vertraust. Dein Agent kann dort Dateien lesen und ändern.</p>
      </>}
      {mode === 'quick' && <><h2>Erst mal eine Frage stellen</h2>
        <p>Deine Session startet im Startordner. Zum Coden empfehlen wir einen eigenen Projektordner. Du kannst dein Projekt auch später zuordnen.</p></>}
      {target && <div className="ive-project-path"><FolderOpen size={16} /><span title={target}>{shortenHome(target)}</span></div>}
      {project.rootError && mode !== 'existing' && <p role="alert">Der Startordner fehlt. <button className="ive-setup-link" type="button" onClick={project.reload}><RotateCw size={13} />Erneut laden</button></p>}
      {project.error && <p role="alert">{project.error}</p>}
    </div>
  </div>
}
