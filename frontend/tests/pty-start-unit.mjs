// Store-level regression for the PTY start handshake: a session must not
// count as running (and input must not be sent) before start_pty is on the
// wire, and a socket that closes during the layout wait must not leave the
// session marked as started. Loads the real store through Vite's SSR loader
// with a fake WebSocket; no server, backend or PTY is involved.
import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'

const mem = new Map()
globalThis.localStorage = {
  getItem: (k) => (mem.has(k) ? mem.get(k) : null),
  setItem: (k, v) => mem.set(k, String(v)),
  removeItem: (k) => mem.delete(k),
  clear: () => mem.clear(),
}
globalThis.window = globalThis.window || Object.assign(new EventTarget(), { location: { protocol: 'http:', host: 'localhost', hostname: 'localhost', search: '' } })
globalThis.WebSocket = globalThis.WebSocket || { CONNECTING: 0, OPEN: 1, CLOSING: 2, CLOSED: 3 }

class FakeWs {
  constructor() { this.readyState = 1; this.sent = [] }
  send(raw) { this.sent.push(JSON.parse(raw)) }
}

let server, useStore, startedSessions
before(async () => {
  server = await createServer({
    root: fileURLToPath(new URL('..', import.meta.url)),
    server: { middlewareMode: true, hmr: false },
    appType: 'custom',
    logLevel: 'error',
  })
  useStore = (await server.ssrLoadModule('/src/state/store.js')).default
  ;({ startedSessions } = await server.ssrLoadModule('/src/lib/terminalWriters.js'))
})
after(async () => { await server?.close() })

const session = (id, extra = {}) => ({ id, workspace_id: 'w', name: id, status: 'exited', pty_alive: false, ...extra })

test('a restart is not reported as running before start_pty is sent', async () => {
  const ws = new FakeWs()
  useStore.setState({ ws, sessions: { a: session('a') }, sessionStarted: {}, sessionPtyStartedAt: {} })
  const ready = useStore.getState().restartSession('a')
  // Synchronously after the call nothing is on the wire yet ...
  assert.equal(ws.sent.length, 0)
  const s = useStore.getState()
  assert.equal(s.sessions.a.pty_alive, false, 'pty_alive must stay false until start_pty is sent')
  assert.ok(!s.sessionStarted.a)

  // ... so a caller asking "is it running?" must wait for the start
  // instead of taking the pty_alive shortcut.
  const order = []
  const ensured = useStore.getState().ensureSessionRunning('a').then((ok) => { order.push(['ensured', ws.sent.length]); return ok })
  assert.equal(await ensured, true)
  assert.equal(await ready, true)
  assert.equal(ws.sent[0].action, 'start_pty')
  assert.deepEqual(order, [['ensured', 1]], 'ensureSessionRunning resolved only after start_pty')
  assert.equal(useStore.getState().sessions.a.pty_alive, true)
  assert.equal(useStore.getState().sessions.a.status, 'idle')
  assert.ok(useStore.getState().sessionStarted.a)
})

test('a socket closing during the layout wait rolls the start back', async () => {
  const ws = new FakeWs()
  useStore.setState({ ws, sessions: { b: session('b') }, sessionStarted: {}, sessionPtyStartedAt: {} })
  const ready = useStore.getState().restartSession('b')
  ws.readyState = 3
  assert.equal(await ready, false)
  assert.equal(ws.sent.length, 0)
  const s = useStore.getState()
  assert.equal(s.sessions.b.pty_alive, false)
  assert.ok(!s.sessionStarted.b)
  assert.ok(!s.sessionPtyStartedAt.b)
  assert.ok(!startedSessions.has('b'))
  // A later ensureSessionRunning on a closed socket reports failure too.
  assert.equal(await useStore.getState().ensureSessionRunning('b'), false)
})

test('typing as a shell opens stays in order and belongs to that shell only', async () => {
  const ws = new FakeWs()
  useStore.setState({ ws, sessions: { live: session('live', { cli_type: 'shell', status: 'idle', pty_alive: true }) }, openTabs: ['live'] })
  const store = useStore.getState()
  store.addSession(session('new', { cli_type: 'shell', status: 'idle' }))
  store.sendTerminalInput('new', 'echo early')
  store.sendTerminalInput('live', 'other')
  store.sendTerminalInput('new', '\r')
  assert.deepEqual(ws.sent, [{ action: 'input', session_id: 'live', data: 'other' }])
  store.setActiveSession('live', { autoStart: false })
  await store.ensureSessionRunning('new')
  store.sendTerminalInput('new', 'next')
  assert.deepEqual(ws.sent.slice(1).map(m => [m.action, m.session_id, m.data]), [
    ['start_pty', 'new', undefined],
    ['input', 'new', 'echo early'],
    ['input', 'new', '\r'],
    ['input', 'new', 'next'],
  ])
})

test('queued keystrokes never cross a connection, closed tab, stop or revoked write access', async () => {
  const ids = ['reconnect', 'closed', 'stopped', 'readonly', 'deleted']
  const first = new FakeWs(), current = new FakeWs()
  const sessions = Object.fromEntries(ids.map(id => [id, session(id, { cli_type: 'shell', status: 'idle' })]))
  useStore.setState({ ws: first, sessions, openTabs: ids })
  const store = useStore.getState()
  const pending = ids.map(id => {
    const ready = store.restartSession(id)
    store.sendTerminalInput(id, 'do not replay\r')
    if (id === 'reconnect') useStore.setState({ ws: current })
    return ready
  })
  store.closeTab('closed')
  store.openSession('closed', { autoStart: false })
  store.stopSession('stopped')
  useStore.setState({ sessions: { ...sessions, readonly: { ...sessions.readonly, read_only: true } } })
  store.removeSession('deleted')
  await Promise.all(pending)
  assert.ok(![...first.sent, ...current.sent].some(m => m.action === 'input'))
  assert.ok(!current.sent.some(m => m.action === 'start_pty' && m.session_id === 'stopped'))
})
