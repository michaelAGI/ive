// Keep the first chat on the same CLI and account the user actually chose.
export const AGENTS = {
  claude: {
    name: 'Claude', tool: 'Claude Code', company: 'Anthropic',
    install: 'https://code.claude.com/docs/en/quickstart', login: 'claude auth login',
  },
  codex: {
    name: 'Codex', tool: 'Codex CLI', company: 'OpenAI',
    install: 'https://developers.openai.com/codex/cli/', login: 'codex login',
  },
}

export function readyAccounts(accounts, cli) {
  return accounts.filter(account => account.type === 'oauth' && account.cli_type === cli &&
    account.status === 'active' && account.credentials_verified_at &&
    account.credentials_present === true && account.id)
}

export function projectPath(root, name) {
  const clean = name.trim()
  if (!root || !clean || clean.startsWith('.') || /[\\/\x00-\x1f]/.test(clean)) return null
  return root.replace(/\/+$/, '') + '/' + clean
}

// These examples are editable drafts. Only the normal composer can send one.
export const STARTERS = {
  site: {
    label: 'Website',
    text: 'Baue mir eine persönliche Website mit einer kurzen Vorstellung, drei Projekten und einem Hell-Dunkel-Schalter. Nutze HTML, CSS und JavaScript. Zeig mir danach, wie ich sie im Browser öffne.',
  },
  game: {
    label: 'Mini-Spiel',
    text: 'Programmiere ein kleines Browser-Spiel, in dem eine Katze Sterne sammelt. Nutze die Pfeiltasten und zeige den Punktestand. Erkläre mir, wie ich das Spiel starte.',
  },
  learn: {
    label: 'Code verstehen',
    text: 'Erkläre mir dieses Projekt in einfachen Worten. Wo startet es, wie führe ich es aus und welche Datei sollte ich zuerst lesen? Ändere noch nichts.',
  },
  own: { label: 'Eigene Idee', text: '' },
}

export function promptFor(key, existingFolder) {
  if (key === 'learn' && !existingFolder) return 'Zeig mir an einem kleinen JavaScript-Beispiel, wie ein Button beim Klicken die Farbe wechselt. Erkläre jede Zeile und ändere noch keine Dateien.'
  return STARTERS[key].text
}
