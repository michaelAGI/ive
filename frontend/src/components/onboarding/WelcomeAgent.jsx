import { useState } from 'react'
import { ArrowUpRight, Check, CircleCheck, Copy, ExternalLink, Loader2, RotateCw, ShieldCheck } from 'lucide-react'
import ProviderLogo from '../ui/ProviderLogo'
import { AGENTS } from '../../lib/welcome'

function CopyAction({ value, label }) {
  const [result, setResult] = useState('')
  async function copy() {
    try {
      await navigator.clipboard.writeText(value)
      setResult('Kopiert')
    } catch { setResult('Kopieren fehlgeschlagen') }
  }
  return <button type="button" className="ive-setup-link" onClick={copy}>
    <Copy size={14} />{result || label}
  </button>
}

function SignIn({ agent }) {
  const { tool, login, available, loading, checking, local, ready, account, accountId } = agent
  if (loading) return <p role="status"><Loader2 className="ive-setup-spin" size={17} /> Ich suche deine Agenten …</p>
  if (available === false) return <>
    <h2>{tool.tool} fehlt noch</h2>
    <p>Installiere {tool.tool} auf dem Computer, auf dem IVE läuft. Komm dann hierher zurück.</p>
    <div className="ive-setup-actions">
      <a className="ive-setup-button" href={tool.install} target="_blank" rel="noopener noreferrer">
        Anleitung öffnen <ExternalLink size={14} />
      </a>
      <button type="button" className="ive-setup-link" onClick={agent.refresh}><RotateCw size={14} />Erneut prüfen</button>
    </div>
  </>
  if (available !== true) return <>
    <h2>Ich konnte {tool.tool} gerade nicht finden.</h2>
    <button className="ive-setup-link" type="button" onClick={agent.refresh}><RotateCw size={14} />Erneut prüfen</button>
  </>
  if (login?.phase === 'opening') return <p role="status"><Loader2 className="ive-setup-spin" size={17} /> Anmeldung wird geöffnet …</p>
  if (login?.phase === 'waiting') return <>
    <h2><Loader2 className="ive-setup-spin" size={16} /> Schließe die Anmeldung im Browser ab.</h2>
    <p>{login.manualUrl
      ? 'Öffne den Anmeldelink in einem privaten Browserfenster. Teile ihn mit niemandem.'
      : 'Komm danach hierher zurück. IVE prüft die Anmeldung automatisch.'}</p>
    {login.manualUrl && <CopyAction value={login.manualUrl} label="Anmeldelink kopieren" />}
    <button className="ive-setup-link" type="button" onClick={agent.stopWaiting}>Nicht mehr warten</button>
  </>
  if (ready) return <>
    <h2><CircleCheck size={18} /> {tool.name} ist bereit</h2>
    <p>{account ? 'Du nutzt das in IVE gespeicherte Konto „' + account.name + '“.' : 'IVE nutzt deine bestehende Anmeldung auf diesem Computer.'}</p>
  </>
  if (accountId) return <>
    <h2>Dieses Konto ist gerade nicht verfügbar.</h2>
    <p>Wähle ein anderes Konto oder die lokale Anmeldung.</p>
    <button type="button" className="ive-setup-link" onClick={agent.refresh}><RotateCw size={14} />Erneut prüfen</button>
  </>
  return <>
    <h2><Check size={17} /> {tool.tool} ist installiert</h2>
    <p>Melde dich im Browser mit deinem {agent.cli === 'codex' ? 'ChatGPT' : 'Claude'}-Konto an. Du nutzt {tool.name} schon im Terminal? Dann prüfe einfach deinen lokalen Login.</p>
    {login?.phase === 'failed' && <p role="alert">Die Anmeldung ist noch nicht bestätigt. Versuche es erneut oder nutze die Anleitung unten.</p>}
    {local === 'signed_out' && <p role="status">Keine lokale Anmeldung gefunden. Melde dich über den Browser an.</p>}
    {local === 'unknown' && <p role="status">Die lokale Anmeldung ließ sich nicht prüfen. Versuch es auf dem Computer, auf dem IVE läuft.</p>}
    <div className="ive-setup-actions">
      <button type="button" className="ive-setup-button" onClick={agent.signIn} disabled={checking}>
        {agent.cli === 'codex' ? 'Mit ChatGPT anmelden' : 'Mit Claude anmelden'}<ArrowUpRight size={16} />
      </button>
      <button type="button" className="ive-setup-link" disabled={checking} onClick={agent.checkLocal}>
        {checking ? <Loader2 className="ive-setup-spin" size={16} /> : <ShieldCheck size={16} />}
        {checking ? 'Prüfe Anmeldung …' : 'Lokalen Login prüfen'}
      </button>
    </div>
    <details>
      <summary>Lieber im Terminal anmelden?</summary>
      <p>Öffne das Terminal auf deinem Computer, führe diesen Befehl aus und folge der Anmeldung. Klicke danach auf „Lokalen Login prüfen“.</p>
      <div className="ive-setup-actions"><code>{tool.login}</code><CopyAction value={tool.login} label="Befehl kopieren" /></div>
    </details>
  </>
}

export default function WelcomeAgent({ agent, onAccounts }) {
  return <div className="ive-setup-body">
    <div className="ive-agent-choices" role="group" aria-label="Agent auswählen">
      {Object.entries(AGENTS).map(([id, entry]) => (
        <button key={id} type="button" aria-pressed={id === agent.cli} aria-label={entry.name}
          disabled={agent.checking || agent.pending} onClick={() => agent.selectAgent(id)}>
          <ProviderLogo provider={id} className="ive-agent-mark" />
          <span><strong>{id === 'claude' ? entry.tool : entry.name}</strong><small>{entry.company}</small></span>
          <i>{agent.cli === id && <Check size={13} strokeWidth={3} />}</i>
        </button>
      ))}
    </div>
    <div className="ive-agent-login" key={agent.cli} aria-live="polite">
      {(agent.saved.length > 0 || agent.accountId) && <label className="ive-setup-field">Konto
        <select value={agent.accountId || ''} disabled={agent.pending || agent.checking}
          onChange={event => agent.selectAccount(event.target.value)}>
          <option value="">Lokale Anmeldung</option>
          {agent.accountId && !agent.account && <option value={agent.accountId} disabled>Konto nicht verfügbar</option>}
          {agent.saved.map(a => <option key={a.id} value={a.id}>{a.name}</option>)}
        </select>
      </label>}
      <SignIn agent={agent} />
      {agent.accountError && <p role="alert">Gespeicherte Konten konnten nicht geladen werden. <button type="button" className="ive-setup-link" onClick={agent.refresh}>Erneut laden</button></p>}
    </div>
    <button type="button" className="ive-setup-link ive-setup-secondary" onClick={onAccounts}>Konten verwalten <ArrowUpRight size={14} /></button>
  </div>
}
