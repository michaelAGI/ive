// Built IVE, real xterm rows and Web Audio. Only the server and PTYs are fixtures.
// npm run build && node tests/terminal-board-output.mjs
import assert from 'node:assert/strict'
import { chromium, webkit } from 'playwright'
import { createTourFixture } from './interactive-onboarding-fixture.mjs'

const engine = process.env.IVE_QA_BROWSER || 'chromium'
const browser = await (engine === 'webkit' ? webkit : chromium).launch()
const ids = Array.from({ length: 8 }, (_, i) => 't' + i)
const sessions = ids.map((id, i) => ({
  id, workspace_id: 'w', name: 'Terminal ' + (i + 1), cli_type: i === 6 ? 'codex' : i === 7 ? 'claude' : 'shell',
  session_type: i < 6 ? 'shell' : 'worker', pty_alive: true, terminal_activity: 'idle',
  agentState: 'idle', status: 'idle', tags: [],
}))

async function openBoard(sounds) {
  const f = await createTourFixture(browser, {
    width: 1728, height: 1080, theme: 'dark', settings: { product_tour_version: '2' },
    workspaces: [{ id: 'w', name: 'Example', path: '/isolated/example' }], sessions,
    storage: {
      'ive.experience-mode.v1': { mode: 'dev' }, 'cc-gridColumns': '3',
      'ive.operator-desk': { activeWorkspaceId: 'w', activeSessionId: 't0', openTabs: ids, showHome: false },
      'ive.grid-session-views': Object.fromEntries(ids.map(id => [id, 'terminal'])),
      'cc-soundEnabled': '1', 'cc-soundVolume': '40', ...sounds,
    },
    initScript: () => {
      // Render to memory so automated checks never play through the speakers.
      window.notes = []
      window.resumes = 0
      const offline = window.offline = new OfflineAudioContext(1, 24000, 48000)
      window.AudioContext = class {
        constructor() { window.audio = this }
        state = 'suspended'
        async resume() { window.resumes++; this.state = 'running' }
        currentTime = 0
        destination = offline.destination
        createGain() { return offline.createGain() }
        createOscillator() {
          const osc = offline.createOscillator()
          const start = osc.start.bind(osc)
          osc.start = time => { window.notes.push(Math.round(osc.frequency.value)); start(time) }
          return osc
        }
      }
    },
  })
  await f.page.goto('http://ive-guide.test/#board')
  await f.page.waitForFunction(() => {
    const rows = [...document.querySelectorAll('.xterm-rows')]
    return rows.length === 8 && rows.every(el => el.innerText.includes('IVE test transport'))
  })
  return f
}

async function checkBoard(sounds, expected) {
  const f = await openBoard(sounds)
  const p = f.page
  const send = (id, event) => f.controls.emit({ session_id: id, ...event })
  const write = (id, text) => send(id, { type: 'output', data: '\x1b[2J\x1b[H' + text })
  const activity = (id, state) => send(id, { type: 'status', status: state === 'working' ? 'running' : 'idle',
    terminal_activity: state, agentState: state === 'working' ? 'working' : 'idle', pty_alive: true })
  let marker = 0
  const flush = async tag => {
    tag += '-' + ++marker
    // All earlier WebSocket frames must have been processed by this point.
    write('t1', tag)
    await p.waitForFunction(tag => document.querySelector('[data-terminal-session="t1"] .xterm-rows')?.innerText.includes(tag), tag)
    return p.evaluate(() => window.notes.splice(0))
  }
  const screen = p.locator('[data-terminal-session="t0"] .xterm-screen')
  const resizeBoard = async (width, height) => {
    const start = f.data.pty.length
    await p.setViewportSize({ width, height })
    const resized = () => new Set(f.data.pty.slice(start).filter(m => m.action === 'resize').map(m => m.session_id))
    const deadline = Date.now() + 5000
    while (resized().size < ids.length && Date.now() < deadline) await p.waitForTimeout(25)
    assert.deepEqual([...resized()].sort(), ids)
  }
  const chime = [784, 1047, 2093]
  try {
    await screen.click({ position: { x: 25, y: 12 } })
    assert.equal(await p.evaluate(() => window.resumes), sounds['cc-soundEnabled'] === '0' ? 0 : 1)
    assert.deepEqual(await flush('startup'), [])
    for (const id of ['t0', 't1']) {
      activity(id, 'working')
      activity(id, 'idle')
      activity(id, 'idle')
      assert.deepEqual(await flush('done-' + id), expected ? chime : [])
    }
    if (!expected) return
    await p.evaluate(() => { window.audio.state = 'interrupted' })
    await p.keyboard.press('Shift')
    assert.equal(await p.evaluate(() => window.resumes), 2)
    for (const [id, source] of [['t6', 'codex_transcript'], ['t7', 'hook'], ['t7', 'hook']]) {
      send(id, { type: 'session_state', state: 'working' })
      send(id, { type: 'prompt_state', state: 'idle' })
      send(id, { type: 'session_state', state: 'idle', source })
      if (source === 'hook') send(id, { type: 'session_idle' })
      assert.deepEqual(await flush('done-' + id + '-' + source), chime)
    }
    activity('t2', 'working')
    activity('t2', 'waiting')
    send('t6', { type: 'session_state', state: 'working' })
    send('t6', { type: 'session_state', state: 'idle', interrupted: true })
    assert.deepEqual(await flush('quiet'), [])

    // Let GET /sessions see the idle shell before its next live status frame.
    // The following frame must neither suppress the sound nor replay it.
    activity('t0', 'working')
    await p.waitForFunction(() => window.notes.length >= 3, undefined, { timeout: 12000 })
    activity('t0', 'idle')
    assert.deepEqual(await flush('poll-first'), chime)

    const audio = await p.evaluate(async () => {
      const samples = (await window.offline.startRendering()).getChannelData(0)
      return Math.max(...samples.map(Math.abs))
    })
    assert(audio > 0.46 && audio < 0.50, 'six 40% chimes rendered in the same offline time slot')
    const from = f.data.pty.length
    const original = await screen.elementHandle()
    for (const id of ids) write(id, id + ' Abend ÄÖÜß\r\n\x1b[1mTest 123\x1b[0m\r\n\x1b[34mLink\x1b[0m')
    const readable = () => p.waitForFunction(ids => ids.every(id => {
      const el = document.querySelector('[data-terminal-session="' + id + '"] .xterm-rows')
      return el?.offsetWidth && el.innerText.includes(id + ' Abend ÄÖÜß') &&
        el.innerText.includes('Test 123') && el.innerText.includes('Link')
    }), ids)
    await readable()
    await resizeBoard(1432, 914)
    await readable()
    await screen.dblclick({ position: { x: 25, y: 12 } })
    await p.locator('.ive-session-screen[data-session-view="t0"]').waitFor()
    await p.keyboard.press('Escape')
    await p.locator('[data-board-screen]').waitFor()
    await resizeBoard(1728, 1080)
    await readable()
    assert(await original.evaluate(el => el === document.querySelector('[data-terminal-session="t0"] .xterm-screen')))
    assert.equal(await p.locator('.xterm-screen canvas').count(), 0)
    assert(!f.data.pty.slice(from).some(msg => ['start_pty', 'stop', 'input'].includes(msg.action)))
    assert.deepEqual(f.errors, [])
  } finally { await f.context.close() }
}

try {
  await checkBoard({}, true)
  await checkBoard({ 'cc-soundEnabled': '0' }, false)
  await checkBoard({ 'cc-soundSessionDone': '0' }, false)
  console.log(engine + ' passed terminal board text and completion sounds')
} finally { await browser.close() }
