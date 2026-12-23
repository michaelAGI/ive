// Shell vocabulary: sidebar, header, footer, status words and details, times,
// settings. The five status words are product vocabulary and stay English in
// every language (e2e checks the words); their details are translated.
import { registerDictionary } from '../i18n.js'

registerDictionary('activity', {
  en: {
    title: 'Anonymous usage count',
    start: 'Start IVE',
    accept: 'By starting IVE, you accept the terms of use (Apache License 2.0).',
    readTerms: 'Read terms of use',
    statistics: 'Optional usage statistics',
    confirmInfo: 'Send your acceptance to AIFOREU once, without an identifier. We only keep the number of confirmations per day. IVE also starts offline.',
    localOnly: 'Keep my acceptance on this Mac only',
    localInfo: 'IVE saves your acceptance on this Mac. Nothing is sent to the counter.',
    enableDays: 'Also count my active days (optional)',
    explain: 'If enabled, IVE sends the date and random codes in the background. You can turn this off in Settings.',
    sendAndStart: 'Send acceptance and start',
    confirmation: 'If you send your acceptance, IVE sends only the license name (Apache-2.0) once via Cloudflare. The server keeps a daily UTC total without individual records. It cannot link this total to active days. Local-only confirmations and failed requests are never sent later.',
    start_keep: 'Accept and start',
    keepOn: 'Your usage count stays on. You can turn it off at any time in General Settings.',
    keepOff: 'Your usage count stays off. You can change this at any time in General Settings.',
    readPrivacy: 'How the counter works',
    operator: 'AIFOREU GmbH, Albert-Einstein-Str. 30, 49076 Osnabrück, Germany (contact@aiforgov.eu) measures how many profiles use IVE for the first time and how many are active each day, week and month. Your choice is saved locally.',
    scope: 'With your permission, IVE uses the time between interactions in an active desktop workspace. Only the UTC date and independent random codes for first use and each period are sent in the background. Opening an idle window does not count.',
    transport: 'Cloudflare handles the connection, including your IP address. Our counter does not log requests or store IP addresses. Its database is in the EU.',
    retention: 'Pending codes are stored locally until confirmed or until the period changes. The counter removes expired daily, weekly and monthly receipt hashes on subsequent writes. Totals and the separate first-use hash and day are retained to avoid double counting. They cannot link later activity to your first use.',
    rights: 'Withdraw your consent at any time under Settings → General Settings → Anonymous usage count. This stops future reports. Prior processing and aggregate totals are unaffected. For access, correction, erasure or other privacy questions, contact us. You can also lodge a complaint with a data protection authority.',
    loading: 'Opening IVE',
    loadError: 'IVE could not read the local startup settings. Check the connection to IVE and try again.',
    saveError: 'IVE could not confirm the saved choice. Try again.',
    retry: 'Try again',
    description: 'On active days, IVE sends the UTC date and random codes to our counter on Cloudflare. They count first use and active profiles per day, week and month.',
    privacy: 'Each period has its own code. No code from your projects, prompts, device details or crash reports are sent. Turning this off stops future reports.',
    on: 'On', off: 'Off',
    locked: 'Disabled by IVE_TELEMETRY.',
    error: 'Could not load or save your choice. Please try again.',
  },
  de: {
    title: 'Anonyme Nutzungszählung',
    start: 'IVE starten',
    accept: 'Beim Start akzeptierst du die Nutzungsbedingungen von IVE (Apache-Lizenz 2.0).',
    readTerms: 'Nutzungsbedingungen lesen',
    statistics: 'Freiwillige Nutzungsstatistik',
    confirmInfo: 'Du sendest deine Bestätigung einmalig ohne Kennung an AIFOREU. Wir speichern nur die Anzahl der Bestätigungen pro Tag. IVE startet auch offline.',
    localOnly: 'Nur auf diesem Mac bestätigen',
    localInfo: 'IVE speichert die Bestätigung nur auf diesem Mac. An den Zähler geht keine Meldung.',
    enableDays: 'Auch meine aktiven Tage zählen (optional)',
    explain: 'Wenn aktiviert, sendet IVE im Hintergrund das Datum und Zufallscodes. Du kannst das in den Einstellungen ausschalten.',
    sendAndStart: 'Bestätigung senden und starten',
    confirmation: 'Wenn du deine Bestätigung übermittelst, sendet IVE einmalig nur den Lizenznamen (Apache-2.0) über Cloudflare. Der Server speichert die Tagessumme in UTC ohne Einzeleinträge. Sie ist nicht mit den aktiven Tagen verknüpft. Lokale Bestätigungen und fehlgeschlagene Übertragungen werden nie nachgesendet.',
    start_keep: 'Akzeptieren und starten',
    keepOn: 'Die Zählung bleibt wie bisher eingeschaltet. Du kannst sie in den allgemeinen Einstellungen jederzeit ausschalten.',
    keepOff: 'Die Zählung bleibt wie bisher ausgeschaltet. Du kannst das in den allgemeinen Einstellungen jederzeit ändern.',
    readPrivacy: 'So funktioniert die Zählung',
    operator: 'Die AIFOREU GmbH, Albert-Einstein-Str. 30, 49076 Osnabrück (contact@aiforgov.eu) zählt, wie viele Profile IVE erstmals nutzen und wie viele pro Tag, Woche und Monat aktiv sind. Deine Wahl wird lokal gespeichert.',
    scope: 'Mit deiner Einwilligung wertet IVE den Zeitabstand zwischen Eingaben im aktiven Arbeitsbereich aus. Im Hintergrund überträgt IVE nur das UTC-Datum und getrennte Zufallscodes für die erste Nutzung und jeden Zeitraum. Ein offenes Fenster allein zählt nicht.',
    transport: 'Cloudflare verarbeitet die Verbindung einschließlich deiner IP-Adresse. Unser Zähler protokolliert keine Anfragen und speichert keine IP-Adressen. Die Datenbank liegt in der EU.',
    retention: 'Die Codes bleiben bis zur Bestätigung oder zum Wechsel des Zeitraums auf deinem Gerät. Beim nächsten Eintrag löscht der Zähler abgelaufene Prüfwerte für Tag, Woche und Monat. Die Summen sowie der separate Prüfwert und der Tag der ersten Nutzung bleiben zur Vermeidung von Doppelzählungen gespeichert. Damit lässt sich spätere Aktivität keiner ersten Nutzung zuordnen.',
    rights: 'Du kannst deine Einwilligung jederzeit unter Einstellungen → General Settings → Anonyme Nutzungszählung widerrufen. Das stoppt künftige Meldungen. Die bisherige Verarbeitung und die Summen bleiben davon unberührt. Für Auskunft, Berichtigung, Löschung und weitere Fragen erreichst du uns per E-Mail. Du kannst dich bei einer Datenschutzaufsicht beschweren.',
    loading: 'IVE wird geöffnet',
    loadError: 'IVE konnte die lokalen Starteinstellungen nicht lesen. Prüfe die Verbindung zu IVE und versuche es erneut.',
    saveError: 'IVE konnte das Speichern nicht bestätigen. Bitte versuche es erneut.',
    retry: 'Erneut versuchen',
    description: 'An aktiven Tagen sendet IVE das UTC-Datum und Zufallswerte an unseren Zähler bei Cloudflare. So erfassen wir die erste Nutzung und aktive Profile pro Tag, Woche und Monat.',
    privacy: 'Jeder Zeitraum hat einen eigenen Zufallswert. Code, Prompts, Gerätedetails und Fehlerberichte bleiben außen vor. Ausschalten stoppt künftige Meldungen.',
    on: 'Ein', off: 'Aus',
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
