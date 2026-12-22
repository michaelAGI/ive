// Shell vocabulary: sidebar, header, footer, status words and details, times,
// settings. The five status words are product vocabulary and stay English in
// every language (e2e checks the words); their details are translated.
import { registerDictionary } from '../i18n.js'

registerDictionary('activity', {
  en: {
    title: 'Anonymous usage count',
    question: 'Help us count active installations?',
    description: 'On days you use IVE, we send the UTC date and random codes to our counter on Cloudflare. They count first use and active installations per day, week and month.',
    control: 'No work content or permanent device ID. You can change this in General Settings.',
    privacy: 'Each period has its own code. No code from your projects, prompts, device details or crash reports are sent. Turning this off stops future reports.',
    decline: 'No thanks', allow: 'Allow', on: 'On', off: 'Off',
    locked: 'Disabled by IVE_TELEMETRY.',
    error: 'Could not load or save your choice. Please try again.',
  },
  de: {
    title: 'Anonyme Nutzungszählung',
    question: 'Dürfen wir diese Installation mitzählen?',
    description: 'An aktiven Tagen sendet IVE das UTC-Datum und Zufallswerte an unseren Zähler bei Cloudflare. So erfassen wir die erste Nutzung und aktive Installationen pro Tag, Woche und Monat.',
    control: 'Ohne Arbeitsinhalte oder feste Gerätekennung. In den Einstellungen jederzeit änderbar.',
    privacy: 'Jeder Zeitraum hat einen eigenen Zufallswert. Code, Prompts, Gerätedetails und Fehlerberichte bleiben außen vor. Ausschalten stoppt künftige Meldungen.',
    decline: 'Nein danke', allow: 'Erlauben', on: 'Ein', off: 'Aus',
    locked: 'Durch IVE_TELEMETRY deaktiviert.',
    error: 'Deine Auswahl konnte nicht geladen oder gespeichert werden. Bitte erneut versuchen.',
  },
})

registerDictionary('githubStar', {
  en: {
    title: 'Enjoying IVE?',
    message: 'A star helps other developers discover IVE.',
    link: 'Star IVE on GitHub',
    dismiss: 'Dismiss GitHub star suggestion',
  },
  de: {
    title: 'Gefällt dir IVE?',
    message: 'Ein Stern hilft anderen, IVE zu finden.',
    link: 'Stern auf GitHub geben',
    dismiss: 'Hinweis zum GitHub-Stern schließen',
  },
})

registerDictionary('nav', {
  en: {
    newTerminal: 'New terminal',
    work: 'Work', projects: 'Projects', setup: 'Set up',
    home: 'Home', board: 'Overview', review: 'Changes', knowledge: 'Knowledge',
    settings: 'Settings', connectors: 'Connectors', phone: 'Phone',
    search: 'Search', searchCommands: 'Search commands', newSession: 'New session', newChat: 'New chat', addProject: 'Add project', projectTools: 'Project tools', withoutProject: 'Without project',
    filterSessions: 'Filter sessions by name or model',
  },
  de: {
    newTerminal: 'Neues Terminal',
    work: 'Arbeiten', projects: 'Projekte', setup: 'Einrichten',
    home: 'Home', board: 'Übersicht', review: 'Änderungen', knowledge: 'Wissen',
    settings: 'Einstellungen', connectors: 'Verbindungen', phone: 'Handy',
    search: 'Suchen', searchCommands: 'Befehle suchen', newSession: 'Neue Session', newChat: 'Neuer Chat', addProject: 'Projekt hinzufügen', projectTools: 'Projektwerkzeuge', withoutProject: 'Ohne Projekt',
    filterSessions: 'Sessions nach Name oder Modell filtern',
  },
})

registerDictionary('header', {
  en: {
    new: 'New', search: 'Search commands', sideChat: 'Chat with Claude', settings: 'Settings',
    newSession: 'Create a new session', hideSidebar: 'Hide sidebar', showSidebar: 'Show sidebar',
    home: 'Home', board: 'Overview', terminal: 'Terminal', toHide: 'to hide',
    expandTerminal: 'Expand terminal', restoreTerminal: 'Restore small terminal', hideTerminal: 'Hide terminal, show overview',
    overview: 'Overview', overviewTitle: 'Session overview: status, latest reply, changed files, checks',
    steps: 'Steps', stepsTitle: 'Show every step the agent took',
    history: 'History', historyTitle: 'Jump through this conversation',
    terminalToggle: 'Toggle PTY Terminal Drawer',
    usage: '{tokens} tokens · {turns}', usageEstimated: 'About {tokens} tokens, estimated from the visible text · {turns}',
    turns: '{n} turns', turn: '1 turn',
  },
  de: {
    new: 'Neu', search: 'Befehle suchen', sideChat: 'Mit Claude chatten', settings: 'Einstellungen',
    newSession: 'Neue Session anlegen', hideSidebar: 'Seitenleiste ausblenden', showSidebar: 'Seitenleiste einblenden',
    home: 'Home', board: 'Overview', terminal: 'Terminal', toHide: 'zum Ausblenden',
    expandTerminal: 'Terminal vergrößern', restoreTerminal: 'Kleines Terminal wiederherstellen', hideTerminal: 'Terminal ausblenden, nur Übersicht',
    overview: 'Übersicht', overviewTitle: 'Session-Übersicht: Status, letzte Antwort, geänderte Dateien, Prüfungen',
    steps: 'Schritte', stepsTitle: 'Jeden Schritt des Agenten zeigen',
    history: 'Verlauf', historyTitle: 'Durch dieses Gespräch springen',
    terminalToggle: 'Terminal ein- oder ausblenden',
    usage: '{tokens} Tokens · {turns}', usageEstimated: 'Etwa {tokens} Tokens, aus dem sichtbaren Text geschätzt · {turns}',
    turns: '{n} Durchläufe', turn: '1 Durchlauf',
  },
})

registerDictionary('foot', {
  en: { connected: 'Connected', reconnecting: 'Reconnecting', today: 'today', share: 'Share session', reconnectingLong: 'Reconnecting to IVE…' },
  de: { connected: 'Verbunden', reconnecting: 'Verbinde neu', today: 'heute', share: 'Session teilen', reconnectingLong: 'Verbindung zu IVE wird neu aufgebaut…' },
})

registerDictionary('status', {
  en: {
    running: 'Running', waiting: 'Waiting', done: 'Done', failed: 'Failed', stopped: 'Stopped',
    replaying: 'Replaying', notStarted: 'Not started', stoppedByYou: 'Stopped by you',
    loginExpired: 'Login expired', usageLimit: 'Usage limit reached', cliExited: 'CLI exited', cliExitedCode: 'CLI exited ({code})',
    lastTurnFailed: 'Last turn failed', needsAnswer: 'Needs your answer', answered: 'Answered',
    filesChanged: '{n} files changed', fileChanged: '1 file changed',
  },
  de: {
    // Product words stay English on purpose.
    running: 'Running', waiting: 'Waiting', done: 'Done', failed: 'Failed', stopped: 'Stopped',
    replaying: 'Wiedergabe', notStarted: 'Nicht gestartet', stoppedByYou: 'Von dir gestoppt',
    loginExpired: 'Login abgelaufen', usageLimit: 'Nutzungslimit erreicht', cliExited: 'CLI beendet', cliExitedCode: 'CLI beendet ({code})',
    lastTurnFailed: 'Letzter Durchlauf fehlgeschlagen', needsAnswer: 'Braucht deine Antwort', answered: 'Beantwortet',
    filesChanged: '{n} Dateien geändert', fileChanged: '1 Datei geändert',
  },
})

registerDictionary('activity', {
  en: {
    run: 'Run {command}?', editing: 'Editing {target}', reading: 'Reading {target}', running: 'Running {target}',
    searching: 'Searching {target}', fetching: 'Fetching {target}', delegating: 'Delegating: {target}', using: '{tool} {target}',
  },
  de: {
    run: '{command} ausführen?', editing: 'Bearbeitet {target}', reading: 'Liest {target}', running: 'Führt aus: {target}',
    searching: 'Sucht {target}', fetching: 'Lädt {target}', delegating: 'Delegiert: {target}', using: '{tool} {target}',
  },
})

registerDictionary('time', {
  en: { now: 'now', seconds: '{n} s ago', minutes: '{n} min ago', hours: '{n} h ago', days: '{n} d ago', runtimeSeconds: '{n} s', runtimeMinutes: '{n} min', runtimeHours: '{h} h', runtimeHoursMinutes: '{h} h {m} min' },
  de: { now: 'jetzt', seconds: 'vor {n} s', minutes: 'vor {n} min', hours: 'vor {n} h', days: 'vor {n} d', runtimeSeconds: '{n} s', runtimeMinutes: '{n} min', runtimeHours: '{h} h', runtimeHoursMinutes: '{h} h {m} min' },
})

registerDictionary('settings', {
  en: { language: 'Language', languageHint: 'Sidebar, header, status details and the three screens. Panels stay English.', en: 'English', de: 'Deutsch' },
  de: { language: 'Sprache', languageHint: 'Seitenleiste, Kopfzeile, Statusdetails und die drei Bildschirme. Panels bleiben Englisch.', en: 'English', de: 'Deutsch' },
})

registerDictionary('terminalColors', {
  en: {
    scope: 'The profile also sets the workspace colors.',
    title: 'Terminal colors', follow: 'Follow IVE theme', custom: 'Custom', preview: 'Terminal color preview',
    background: 'Background', foreground: 'Text', cursor: 'Cursor', selectionBackground: 'Selection',
    ansi: 'ANSI colors', bright: '{color} (bright)', black: 'Black', red: 'Red', green: 'Green',
    yellow: 'Yellow', blue: 'Blue', magenta: 'Magenta', cyan: 'Cyan', white: 'White',
  },
  de: {
    scope: 'Das Profil bestimmt auch die Farben der Oberfläche.',
    title: 'Terminalfarben', follow: 'IVE-Design folgen', custom: 'Eigene Farben', preview: 'Vorschau der Terminalfarben',
    background: 'Hintergrund', foreground: 'Text', cursor: 'Cursor', selectionBackground: 'Markierung',
    ansi: 'ANSI-Farben', bright: '{color} (hell)', black: 'Schwarz', red: 'Rot', green: 'Grün',
    yellow: 'Gelb', blue: 'Blau', magenta: 'Magenta', cyan: 'Cyan', white: 'Weiß',
  },
})
