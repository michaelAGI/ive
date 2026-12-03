// Opening a terminal: browser regression with an isolated Vite server and
// fully mocked API + WebSocket. No real backend, PTY, or session is touched.
//
// The mocked PTY behaves like a full-screen TUI (Claude Code): on start_pty /
// resize / resume_pty it repaints a box exactly cols x rows big, with a prompt
// on the last row. If the PTY size disagrees with what is visible, the box is
// visibly cut off or wraps, which is what the screenshots are for.
//
// A terminal always has the size of the box it is shown in (the fit rule at
// the top of src/components/chat/Terminal.jsx): no tile crops its terminal
// and none scrolls sideways.
//
// Where a terminal opens today: a plain terminal (shell) fills its tab right
// away. An agent session opens as a chat with its terminal parked
// (src/screens/SessionScreen.jsx); the header's Terminal button opens it in
// the drawer. Its PTY started while parked, so that first opening resizes the
// PTY once.
//
//   node tests/terminal-open.mjs            # checks + screenshots
//   IVE_SHOT_DIR=../review-terminal/after node tests/terminal-open.mjs
import assert from 'node:assert/strict'
import { mkdtemp, mkdir, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { chromium, webkit } from 'playwright'
import { createServer } from 'vite'
import { readFile } from 'node:fs/promises'
// Seed the current tour version so the first-run tour does not cover the app.
import { TOUR_VERSION, tourStorageKey } from '../src/lib/onboarding.js'

const cliFeatures = JSON.parse(await readFile(new URL('./fixtures/cli-profiles.json', import.meta.url), 'utf8'))

const shotDir = resolve(process.env.IVE_SHOT_DIR || join(tmpdir(), 'ive-terminal-open'))
const strict = process.env.IVE_STRICT !== '0'
await mkdir(shotDir, { recursive: true })

const testDir = await mkdtemp(join(tmpdir(), 'ive-terminal-vite-'))
const server = await createServer({
  root: fileURLToPath(new URL('..', import.meta.url)),
  cacheDir: join(testDir, 'node_modules', '.vite'),
  server: { host: '127.0.0.1', port: Number(process.env.IVE_TEST_PORT || 5182), strictPort: true, open: false },
  logLevel: 'error',
})
await server.listen()
const url = server.resolvedUrls.local[0]
const browser = await (process.env.IVE_QA_BROWSER === 'webkit' ? webkit : chromium).launch()

const results = []
const failures = []
// Known limitation outside this test's scope (overview density): logged, not failed.
const note = (name, ok, detail = '') => {
  results.push({ name, ok: !!ok, detail, note: true })
  console.log(`${ok ? 'PASS' : 'NOTE'} ${name}${detail ? ` (${detail})` : ''}`)
}
const check = (name, ok, detail = '') => {
  results.push({ name, ok: !!ok, detail })
  console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? ` (${detail})` : ''}`)
  if (!ok) failures.push(name)
}

const ws = { id: 'ws', name: 'IVE product', path: '/isolated/project', color: '#1647ff' }
const mkSession = (i, extra = {}) => ({
  id: `s${i}`, workspace_id: 'ws', name: `Agent ${i + 1}`, cli_type: 'claude', model: 'sonnet',
  status: 'running', pty_alive: true, session_type: 'worker', archived: 0, tags: [], ...extra,
})

// Full-screen TUI frame for a given size.
function tuiFrame(name, cols, rows) {
  const inner = Math.max(0, cols - 2)
  const title = ` ${name} · PTY ${cols}x${rows} `.slice(0, inner)
  const top = '╭' + title + '─'.repeat(Math.max(0, inner - title.length)) + '╮'
  const bottom = '╰' + '─'.repeat(inner) + '╯'
  const line = (text = '') => '│' + text.slice(0, inner).padEnd(inner, ' ') + '│'
  const body = []
  for (let r = 0; r < rows - 3; r++) body.push(line(r === 0 ? ' Welcome to the mocked agent.' : r === rows - 4 ? ' last body row' : ''))
  const prompt = ('> ' + '').padEnd(cols, ' ').slice(0, cols)
  // Alt screen, home, draw everything, park cursor after the prompt.
  return '\x1b[?1049h\x1b[H\x1b[2J' + [top, ...body, bottom].join('\r\n') + '\r\n' + prompt + `\x1b[${rows};3H`
}

async function setup(viewport, { sessions, openTabs = [], board = true, activeSessionId = null }) {
  const context = await browser.newContext({ viewport, reducedMotion: 'reduce', deviceScaleFactor: 1 })
  await context.addInitScript((board) => {
    localStorage.setItem('cc-pwa-install-dismissed-v1', '1')
    localStorage.setItem('ive_client_name', 'Terminal QA')
    localStorage.setItem('cc-soundEnabled', '0')
    // The board only exists in the Dev experience: with terminal tiles, or
    // with chat tiles when terminal board mode is off (`board: false`).
    localStorage.setItem('ive.experience-mode.v1', JSON.stringify({ mode: 'dev' }))
    localStorage.setItem('cc-terminalBoardMode', board ? '1' : '0')
    localStorage.removeItem('cc-gridColumns')
    localStorage.removeItem('ive.terminal-drawer')
  }, board)
  const ptyMsgs = []
  const state = { sessions: [...sessions], created: 0 }
  await context.routeWebSocket('**/ws', (socket) => {
    socket.onMessage((raw) => {
      let msg
      try { msg = JSON.parse(String(raw)) } catch { return }
      if (msg.action === 'input') { ptyMsgs.push({ action: 'input', id: msg.session_id, data: msg.data, t: Date.now() }); return }
      if (!['start_pty', 'resize', 'resume_pty'].includes(msg.action)) return
      ptyMsgs.push({ action: msg.action, id: msg.session_id, cols: msg.cols, rows: msg.rows, t: Date.now() })
      const s = state.sessions.find((x) => x.id === msg.session_id)
      // Real PTYs answer SIGWINCH after a short delay.
      setTimeout(() => socket.send(JSON.stringify({ type: 'output', session_id: msg.session_id, data: tuiFrame(s?.name || msg.session_id, msg.cols, msg.rows) })), 30)
    })
  })
  await context.route('**/api/**', async (route) => {
    const req = route.request(), u = new URL(req.url()), p = u.pathname.slice(4), method = req.method()
    let value = []
    if (p === '/extensions') value = { edition: 'integrated-dev', extensions: [{ id: 'sandbox' }] }
    else if (p === '/whoami') value = { actor_kind: 'localhost', mode: 'full', label: 'QA' }
    else if (p.startsWith('/settings/')) value = { value: p.endsWith('/product_tour_version') ? String(TOUR_VERSION) : 'qa' }
    else if (p === '/settings') value = {}
    else if (p === '/workspaces') value = [ws]
    else if (p === '/sessions' && method === 'GET') value = state.sessions
    else if (p === '/sessions' && method === 'POST') {
      const body = req.postDataJSON() || {}
      // Like the backend, keep the requested kind: "shell" is a plain terminal.
      const s = mkSession(100 + state.created++, { name: body.name || `New agent ${state.created}`, cli_type: body.cli_type || 'claude', status: 'idle', pty_alive: false })
      state.sessions.push(s); value = s
    }
    else if (p === '/cli-info/features') value = cliFeatures
    else if (p === '/cli-info') value = { available_clis: { claude: true, codex: true }, version: 'QA' }
    else if (p.endsWith('/brainstormer')) value = {}
    else if (p.endsWith('/files')) value = { items: [] }
    else if (p.endsWith('/output')) value = { output: '' }
    else if (p === '/runtime/status') value = { multiplayer: { enabled: false }, tunnel: { running: false } }
    else if (p === '/overview') value = { workspace_total: 1, detail_limit: 5, workspaces: [{ ...ws, sessions: { total: state.sessions.length, by_status: {} }, blocked_sessions: { total: 0, items: [] }, test_queue: { depth: 0, running_total: 0, running: null }, open_tasks: { total: 0, items: [] }, active_research: { total: 0, items: [] } }] }
    else if (method !== 'GET') value = {}
    await route.fulfill({ json: value })
  })
  const page = await context.newPage()
  page.setDefaultTimeout(10000)
  const errors = []
  page.on('pageerror', (e) => errors.push(e.message))
  await page.goto(url)
  await page.waitForFunction(() => document.querySelector('#root')?.children.length > 0)
  await page.waitForTimeout(600)
  if (openTabs.length) {
    await page.evaluate(async ({ sessions, openTabs, activeSessionId }) => {
      const store = (await import('/src/state/store.js')).default
      const { startedSessions } = await import('/src/lib/terminalWriters.js')
      // Restored tabs whose PTY is already running in the backend.
      openTabs.forEach((id) => startedSessions.add(id))
      store.setState({
        sessions: Object.fromEntries(sessions.map((s) => [s.id, s])), openTabs,
        activeSessionId: activeSessionId || openTabs[0], activeWorkspaceId: 'ws', showHome: false,
        gridLayout: 'equal', activeGridTemplateId: null,
      })
    }, { sessions, openTabs, activeSessionId })
    await page.waitForTimeout(1200)
  }
  return { context, page, ptyMsgs, errors, state }
}

// Geometry of a session's visible terminal: cell box, wrapper, xterm grid,
// whether it is on screen, whether the last row is cut, and what the PTY got.
async function inspect(page, id) {
  return page.evaluate(async (id) => {
    const { terminalControls } = await import('/src/lib/terminalWriters.js')
    const store = (await import('/src/state/store.js')).default.getState()
    const cell = document.querySelector(`[data-session-view="${id}"]`)
    if (!cell) return { mounted: false }
    const r = cell.getBoundingClientRect()
    const xterm = cell.querySelector('.xterm')
    const screen = cell.querySelector('.xterm-screen')
    const wrapper = xterm?.parentElement?.parentElement
    const size = terminalControls.get(id)?.getSize?.()
    const wr = wrapper?.getBoundingClientRect()
    const sr = screen?.getBoundingClientRect()
    const ae = document.activeElement
    return {
      mounted: true,
      visible: r.width > 50 && r.height > 50 && getComputedStyle(cell).display !== 'none',
      // The terminal itself is on screen (a tile far below the fold parks it).
      shown: !!wrapper && wrapper.clientWidth >= 20 && wrapper.clientHeight >= 20,
      inViewport: r.top >= 0 && r.left >= 0 && r.bottom <= innerHeight + 1 && r.right <= innerWidth + 1,
      cell: { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) },
      size,
      // Nothing to scroll to sideways, and no part of the character grid outside the box.
      hScroll: wrapper ? wrapper.scrollWidth > wrapper.clientWidth || xterm.parentElement.scrollWidth > xterm.parentElement.clientWidth : null,
      cropped: wr && sr ? sr.right > wr.right + 0.5 || sr.left < wr.left - 0.5 : null,
      vScroll: wrapper ? wrapper.scrollHeight > wrapper.clientHeight + 2 : null,
      lastRowCut: wr && sr ? sr.bottom > wr.bottom + 1 : null,
      unusedRows: wr && sr && size ? Math.floor((wr.bottom - sr.bottom) / (sr.height / size.rows)) : null,
      unusedCols: wr && sr && size ? Math.floor((wr.right - sr.right) / (sr.width / size.cols)) : null,
      focused: !!(ae && cell.contains(ae) && ae.classList.contains('xterm-helper-textarea')),
      active: store.activeSessionId === id,
    }
  }, id)
}

const sizeMsgs = (msgs, id) => msgs.filter((m) => m.id === id && m.action !== 'input')
const lastPty = (msgs, id) => sizeMsgs(msgs, id).at(-1)
const firstPty = (msgs, id) => sizeMsgs(msgs, id)[0]
const shot = (page, name) => page.screenshot({ path: join(shotDir, `${name}.png`) })
const until = async (fn, ms = 10000) => {
  const end = Date.now() + ms
  while (Date.now() < end) {
    if (await fn()) return true
    await new Promise((r) => setTimeout(r, 50))
  }
  return false
}
// An agent session opens as a chat. The header's Terminal button (⌘J) opens
// its terminal in the drawer and hands it the keyboard.
async function openTerminal(page, id) {
  await page.locator(`.ive-session-screen[data-session-view="${id}"]`).waitFor()
  await page.locator('.ive-header').getByRole('button', { name: /^Terminal(?: \(.+\))?$/ }).click()
  await page.waitForFunction((id) => document.querySelector(`[data-session-view="${id}"] .xterm`), id)
}
const onBoard = (page) => page.locator('[data-board-screen]').waitFor({ timeout: 5000 }).then(() => true, () => false)

const viewports = [
  { name: '1440x900', width: 1440, height: 900 },
  { name: '1280x800', width: 1280, height: 800 },
  { name: '1920x1080', width: 1920, height: 1080 },
  { name: '900x700', width: 900, height: 700 },
]
const four = [0, 1, 2, 3].map((i) => mkSession(i))

try {
  // 0. The board with four restored terminals. Every tile that shows its
  //    terminal holds all of it (nothing cropped, nothing to scroll sideways)
  //    and its PTY has exactly xterm's size. The same holds for one of them
  //    opened full size, and for the board after coming back.
  for (const vp of viewports) {
    const ids = four.map((s) => s.id)
    const { context, page, ptyMsgs, errors } = await setup(vp, { sessions: four, openTabs: ids })
    const call = (fn, arg) => page.evaluate(async ({ src, arg }) => {
      const store = (await import('/src/state/store.js')).default
      // eslint-disable-next-line no-new-func
      return new Function('store', 'arg', `return (${src})(store, arg)`)(store, arg)
    }, { src: fn.toString(), arg })
    const boardChecks = async (label) => {
      const tiles = await Promise.all(ids.map((x) => inspect(page, x)))
      const shown = ids.filter((x, i) => tiles[i].shown)
      const detail = shown.map((x) => { const t = tiles[ids.indexOf(x)]; const l = lastPty(ptyMsgs, x); return `${x} xterm ${t.size.cols}x${t.size.rows} pty ${l?.cols}x${l?.rows} in ${t.cell.w}x${t.cell.h}px` }).join(', ')
      // A tile parks its terminal only while it is off screen.
      const onScreen = ids.filter((x, i) => tiles[i].inViewport)
      check(`${vp.name} ${label}: every tile on screen shows its terminal`, shown.length > 0 && onScreen.every((x) => shown.includes(x)), `${shown.length} shown, ${onScreen.length} of ${ids.length} on screen`)
      check(`${vp.name} ${label}: every shown PTY has the size of its tile's xterm`, shown.every((x) => { const t = tiles[ids.indexOf(x)]; const l = lastPty(ptyMsgs, x); return !!l && l.cols === t.size.cols && l.rows === t.size.rows }), detail)
      check(`${vp.name} ${label}: nothing to scroll sideways, nothing cropped, last row not cut off`, shown.every((x) => { const t = tiles[ids.indexOf(x)]; return t.hScroll === false && t.cropped === false && t.lastRowCut === false }),
        shown.map((x) => { const t = tiles[ids.indexOf(x)]; return `${t.hScroll}/${t.cropped}/${t.lastRowCut}` }).join(','))
    }
    await boardChecks('board')
    await shot(page, `${vp.name}-0-board`)
    // Open one full size (the drawer's expand button) and come back.
    await call((store) => { store.getState().setTerminalExpanded('s0', true); store.getState().goSession('s0') })
    await page.waitForTimeout(900)
    {
      const g = await inspect(page, 's0')
      const last = lastPty(ptyMsgs, 's0')
      await shot(page, `${vp.name}-0-opened-full`)
      check(`${vp.name} opened full size: PTY size matches xterm`, g.shown && !!last && last.cols === g.size.cols && last.rows === g.size.rows, `pty ${last?.cols}x${last?.rows}, xterm ${g.size?.cols}x${g.size?.rows} in ${g.cell?.w}x${g.cell?.h}px`)
      check(`${vp.name} opened full size: nothing to scroll sideways, nothing cropped, last row not cut off`, g.hScroll === false && g.cropped === false && g.lastRowCut === false, `${g.hScroll}/${g.cropped}/${g.lastRowCut}`)
      check(`${vp.name} opened full size: no wasted rows/cols`, g.unusedRows <= 1 && g.unusedCols <= 2, `rows ${g.unusedRows} cols ${g.unusedCols}`)
    }
    await call((store) => store.getState().goOverview())
    await page.waitForTimeout(900)
    await boardChecks('back on the board')
    check(`${vp.name} board: no page errors`, errors.length === 0, errors.join(' | '))
    await context.close()
  }
  for (const vp of viewports) {
    // 1. "+" in the header -> "New tab" chooser, with 4 terminals already open.
    //    It offers a Terminal (a shell that fills the tab right away) and a
    //    Session (an agent; the full dialog and then "Create Session").
    for (const kind of ['terminal', 'session']) {
      const { context, page, ptyMsgs, errors } = await setup(vp, { sessions: four, openTabs: four.map((s) => s.id) })
      const label = `${vp.name} new ${kind}`
      const id = 's100'
      if (kind === 'terminal') await shot(page, `${vp.name}-0-grid-before`)
      await page.getByRole('button', { name: 'Create a new session' }).click()
      const chooser = page.locator('[data-quick-start]')
      if (kind === 'terminal') {
        await chooser.getByRole('button', { name: /^Terminal Your shell/ }).click()
        await page.waitForFunction((id) => document.querySelector(`[data-session-view="${id}"] .xterm`), id)
      } else {
        await chooser.getByRole('button', { name: /^Session Choose an agent/ }).click()
        await page.getByRole('button', { name: 'Create Session' }).click()
        // The agent session opens as a chat; its PTY starts right away, with
        // the terminal still parked. Then open the terminal.
        await page.locator(`.ive-session-screen[data-session-view="${id}"]`).waitFor()
        const started = await until(() => !!firstPty(ptyMsgs, id))
        const chat = await inspect(page, id)
        check(`${label}: opens as a chat on screen, its PTY started with the terminal parked`, started && chat.visible && chat.inViewport && chat.active && !chat.shown, JSON.stringify(chat.cell))
        await openTerminal(page, id)
      }
      await page.waitForTimeout(1500)
      const g = await inspect(page, id)
      const first = firstPty(ptyMsgs, id), last = lastPty(ptyMsgs, id)
      await shot(page, `${vp.name}-1-new-${kind}`)
      check(`${label}: terminal fully on screen`, g.visible && g.inViewport && g.shown, JSON.stringify(g.cell))
      check(`${label}: terminal gets keyboard focus`, g.focused && g.active)
      check(`${label}: uses most of the window (>=60% width)`, g.cell.w >= (vp.width - 300) * 0.6, `${g.cell.w}px`)
      check(`${label}: PTY size matches xterm`, last && last.cols === g.size.cols && last.rows === g.size.rows, `pty ${last?.cols}x${last?.rows}`)
      check(`${label}: no horizontal scrollbar`, g.hScroll === false)
      check(`${label}: last row not cut off`, g.lastRowCut === false && g.vScroll === false)
      check(`${label}: no wasted rows/cols`, g.unusedRows <= 1 && g.unusedCols <= 2, `rows ${g.unusedRows} cols ${g.unusedCols}`)
      // The backend ignores same-size resizes, so only distinct sizes cause a
      // TUI redraw (SIGWINCH).
      const sizes = new Set(sizeMsgs(ptyMsgs, id).map((m) => `${m.cols}x${m.rows}`))
      if (kind === 'terminal') {
        // A freshly opened terminal should never get one.
        check(`${label}: PTY started with fitted size`, first && first.action === 'start_pty' && g.size && first.cols === g.size.cols && first.rows === g.size.rows, `start ${first?.cols}x${first?.rows}, shown ${g.size?.cols}x${g.size?.rows}`)
        check(`${label}: PTY never resized after start (no TUI redraw)`, sizes.size === 1, [...sizes].join(' -> '))
      } else {
        // The agent's PTY started before its terminal had a box, so opening
        // the terminal may resize it once (fit rule 4), never more.
        const starts = sizeMsgs(ptyMsgs, id).filter((m) => m.action === 'start_pty').length
        check(`${label}: PTY started once`, first?.action === 'start_pty' && starts === 1, `${starts} start_pty`)
        check(`${label}: PTY resized at most once when its terminal opened (one TUI redraw)`, sizes.size <= 2, [...sizes].join(' -> '))
      }
      // Way back to the overview must be obvious and work: "Overview" in the sidebar.
      const back = page.locator('#ive-project-sidebar [data-nav="board"]')
      const backVisible = await back.isVisible().catch(() => false)
      check(`${label}: "Overview" visible in the sidebar`, backVisible && /^Overview/.test((await back.innerText()).trim()))
      if (backVisible) {
        await back.click()
        check(`${label} overview: "Overview" leads back to the board`, await onBoard(page))
        await page.waitForTimeout(900)
        await shot(page, `${vp.name}-2-${kind}-back-to-overview`)
        check(`${label} overview: the session just used stays on screen`, (await inspect(page, id)).inViewport)
        const ids = ['s0', 's1', 's2', 's3', id]
        const after = await Promise.all(ids.map((x) => inspect(page, x)))
        const mism = ids.filter((x, i) => { const l = lastPty(ptyMsgs, x); return after[i].shown && l && (l.cols !== after[i].size.cols || l.rows !== after[i].size.rows) })
        check(`${label} overview: every visible PTY matches its cell`, mism.length === 0, mism.join(','))
        check(`${label} overview: no scrollbars, nothing cropped`, after.every((a) => !a.shown || (a.hScroll === false && a.cropped === false)), after.map((a) => `${a.hScroll}/${a.cropped}`).join(','))
      }
      check(`${label}: no page errors`, errors.length === 0, errors.join(' | '))
      await context.close()
    }
    // 2. Clicking an existing session in the sidebar while 4 are open: it
    //    opens as a chat, its terminal is one click away.
    {
      const sessions = [...four, mkSession(4)]
      const { context, page, errors } = await setup(vp, { sessions, openTabs: four.map((s) => s.id) })
      const item = page.getByText('Agent 5', { exact: true }).first()
      if (await item.isVisible().catch(() => false)) {
        await item.click()
        await openTerminal(page, 's4')
        await page.waitForTimeout(1200)
        const g = await inspect(page, 's4')
        await shot(page, `${vp.name}-3-open-existing`)
        check(`${vp.name} existing: on screen, focused`, g.visible && g.inViewport && g.focused, JSON.stringify(g.cell))
        check(`${vp.name} existing: no horizontal scrollbar`, g.hScroll === false)
      } else {
        check(`${vp.name} existing: sidebar entry visible`, false)
      }
      check(`${vp.name} existing: no page errors`, errors.length === 0, errors.join(' | '))
      await context.close()
    }
  }
  // 4. Overview scrolled down, open the last tile: it must start on screen.
  //    Eight sessions, so that the board really scrolls at this size.
  {
    const eight = Array.from({ length: 8 }, (_, i) => mkSession(i))
    const { context, page, ptyMsgs } = await setup({ width: 1280, height: 800 }, { sessions: eight, openTabs: eight.map((s) => s.id) })
    const scrollTop = await page.evaluate(() => { const g = document.querySelector('[data-terminal-grid]') || document.querySelector('[data-session-view]').parentElement; g.scrollTop = g.scrollHeight; return g.scrollTop })
    check('scrolled overview: the board is scrolled down', scrollTop > 0, `scrollTop ${scrollTop}`)
    await page.waitForTimeout(300)
    await page.getByRole('button', { name: 'Open Agent 8', exact: true }).click()
    await openTerminal(page, 's7')
    await page.waitForTimeout(900)
    const g = await inspect(page, 's7')
    await shot(page, 'scrolled-overview-open')
    check('open from scrolled overview: focused terminal fully on screen', g.visible && g.inViewport && g.shown && g.cell.y < 250, JSON.stringify(g.cell))
    check('open from scrolled overview: keyboard focus in terminal', g.focused)
    // 5. Escape. In an opened session it leads back to the Board, also when
    //    typed in the terminal, and is then not sent to the agent (the Escape
    //    stack in App.jsx: "Session → Board, including when the enlarged
    //    terminal has focus"; terminal-doubleclick.mjs holds the same).
    const escapes = (id) => ptyMsgs.filter((m) => m.action === 'input' && m.id === id && m.data === '\x1b').length
    await page.keyboard.press('Escape')
    check('Escape inside the session terminal returns to the Board', await onBoard(page))
    check('Escape inside the session terminal is not sent to the agent', escapes('s7') === 0, `${escapes('s7')}`)
    //    On the Board there is no level to leave: Escape typed in a tile's
    //    terminal goes to the agent (interrupt) and the Board stays.
    await page.locator('[data-session-view="s6"] .xterm-screen').click({ position: { x: 40, y: 25 } })
    await page.waitForTimeout(300)
    await page.keyboard.press('Escape')
    check('Escape inside a board terminal reaches the agent', await until(() => escapes('s6') === 1, 3000), `${escapes('s6')}`)
    check('Escape inside a board terminal stays on the Board', await page.locator('[data-board-screen]').isVisible())
    // Escape outside the terminal still returns to the overview.
    await page.getByRole('button', { name: 'Open Agent 2', exact: true }).click()
    await page.locator('.ive-session-screen[data-session-view="s1"]').waitFor()
    // Opening a session hands the keyboard to its message box, so move focus
    // back to the chrome before testing chrome Escape.
    await page.waitForTimeout(300)
    await page.evaluate(() => document.activeElement?.blur())
    await page.keyboard.press('Escape')
    check('Escape outside the terminal returns to overview', await onBoard(page))
    await context.close()
  }
  // 6. Board with chat tiles (terminal board mode off): the new session is
  //    shown large as well, not appended below the fold.
  {
    const { context, page, errors } = await setup({ width: 1440, height: 900 }, { sessions: four, openTabs: four.map((s) => s.id), board: false })
    await page.getByRole('button', { name: 'Create a new session' }).click()
    await page.locator('[data-quick-start]').getByRole('button', { name: /^Session Choose an agent/ }).click()
    await page.getByRole('button', { name: 'Create Session' }).click()
    await page.waitForFunction(() => document.querySelector('[data-session-view="s100"]'))
    await page.waitForTimeout(1200)
    const g = await inspect(page, 's100')
    await shot(page, 'chat-view-new-session')
    check('chat view: new session fully on screen and large', g.visible && g.inViewport && g.cell.w > 900, JSON.stringify(g.cell))
    check('chat view: no page errors', errors.length === 0, errors.join(' | '))
    await context.close()
  }
  // 3. Reload with 4 restored terminals: focus must stay on the active one.
  {
    const { context, page } = await setup({ width: 1440, height: 900 }, { sessions: four, openTabs: four.map((s) => s.id), activeSessionId: 's1' })
    await page.waitForTimeout(800)
    const active = await page.evaluate(async () => (await import('/src/state/store.js')).default.getState().activeSessionId)
    check('restore: active session not stolen by mounting terminals', active === 's1', active)
    await context.close()
  }
} finally {
  await writeFile(join(shotDir, 'results.json'), JSON.stringify(results, null, 2))
  await browser.close()
  await server.close()
  await rm(testDir, { recursive: true, force: true })
}
const checks = results.filter((r) => !r.note)
console.log(`\n${checks.length - failures.length}/${checks.length} checks passed, ${results.filter((r) => r.note && !r.ok).length} notes. Screenshots: ${shotDir}`)
if (failures.length && strict) process.exitCode = 1
