// Run against the built UI: npm run build && node tests/terminal-colors.mjs
import assert from 'node:assert/strict'
import { mkdir } from 'node:fs/promises'
import { join } from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium, webkit } from 'playwright'
import { createTourFixture } from './interactive-onboarding-fixture.mjs'

const engine = process.env.IVE_QA_BROWSER || 'chromium'
const browser = await (engine === 'webkit' ? webkit : chromium).launch()
const out = process.env.IVE_SHOT_DIR
if (out) await mkdir(out, { recursive: true })
try {
  const f = await createTourFixture(browser, {
    width: 1280, height: 900, settings: { product_tour_version: '2' },
    workspaces: [{ id: 'w', name: 'Website', path: '/isolated/website' }],
    sessions: ['s', 't'].map(id => ({ id, workspace_id: 'w', name: 'Session ' + id, cli_type: 'claude',
      model: 'sonnet', status: 'idle', pty_alive: true, session_type: 'worker', tags: [] })),
    storage: { 'ive.experience-mode.v1': { mode: 'dev', provider: 'claude' },
      'ive.operator-desk': { activeWorkspaceId: 'w', activeSessionId: 's', openTabs: ['s', 't'], showHome: false } },
  })
  const p = f.page
  const screen = p.locator('[data-terminal-session="s"] .xterm-screen')
  const select = p.getByLabel('Terminal colors', { exact: true })
  const verifyBackground = async (rgb) => {
    await p.waitForFunction(expected => {
      const viewports = [...document.querySelectorAll('[data-terminal-session] .xterm-viewport')]
      return viewports.length === 2 && viewports.every(viewport =>
        [viewport, viewport.closest('[data-terminal-session]')].every(node => getComputedStyle(node).backgroundColor === expected))
    }, rgb)
  }
  async function verifyChrome(name, scheme, background, accent) {
    // The shell animates surface changes. Read the painted colors at rest.
    await p.waitForFunction(hex => {
      const expected = 'rgb(' + hex.slice(1).match(/../g).map(c => parseInt(c, 16)).join(', ') + ')'
      return getComputedStyle(document.body).backgroundColor === expected
    }, background)
    const actual = await p.evaluate(() => {
      const root = document.documentElement
      const style = getComputedStyle(root)
      const token = key => style.getPropertyValue('--x-' + key).trim().toLowerCase()
      const rgb = hex => 'rgb(' + hex.slice(1).match(/../g).map(c => parseInt(c, 16)).join(', ') + ')'
      const header = document.querySelector('.ive-header')
      const panel = document.querySelector('[data-settings-content]')
      return {
        name: root.dataset.terminalProfile, scheme: root.dataset.theme, bg: token('bg'),
        accent: token('accent'), focus: token('focus'), link: token('link'),
        meta: document.querySelector('meta[name="theme-color"]').content,
        bodyMatches: getComputedStyle(document.body).backgroundColor === rgb(token('bg')),
        sidebarMatches: getComputedStyle(document.querySelector('.x-sidebar')).backgroundColor === rgb(token('bg')),
        headerMatches: getComputedStyle(header).backgroundColor === rgb(token('bg')),
        panelMatches: !panel || getComputedStyle(panel).backgroundColor === rgb(token('surface')),
      }
    })
    assert.deepEqual(actual, { name, scheme, bg: background, meta: background,
      accent: accent || actual.accent, link: accent || actual.accent, focus: accent || actual.accent,
      bodyMatches: true, sidebarMatches: true, headerMatches: true, panelMatches: true })
  }
  // Ask the renderer via the terminal protocol. This also covers WebGL, where
  // foreground and ANSI colors are painted into a canvas without styled spans.
  async function verifyRenderer(code, color) {
    const start = f.data.pty.length
    f.controls.emit({ type: 'output', session_id: 's', data: '\x1b]' + code + ';?\x07' })
    const expected = 'rgb:' + color.match(/../g).map(pair => pair + pair).join('/')
    for (let i = 0; i < 80; i++) {
      if (f.data.pty.slice(start).some(frame => frame.action === 'input' && frame.session_id === 's' && frame.data.toLowerCase().includes(expected))) return
      await delay(50)
    }
    assert.fail('Renderer did not report ' + expected + ' for OSC ' + code)
  }
  await p.goto('http://ive-guide.test/#session-s')
  await p.locator('.ive-header').getByRole('button', { name: /^Terminal(?: \(.+\))?$/ }).click()
  await screen.waitFor()
  const original = await screen.elementHandle()
  await screen.click({ button: 'right', position: { x: 45, y: 30 } })
  await p.getByRole('menuitem', { name: 'Terminal colors…' }).click()
  await select.waitFor()
  assert.equal(await select.inputValue(), 'app')
  const countStarts = () => f.data.pty.filter(x => ['start_pty', 'resume_pty', 'stop'].includes(x.action)).length
  const before = countStarts()
  await select.selectOption('Codex · Clear Dark')
  await verifyBackground('rgb(33, 39, 52)')
  await verifyChrome('Codex · Clear Dark', 'dark', '#212734', '#89b4fa')
  await verifyRenderer('10', 'e6e6e6')
  await verifyRenderer('12', '929292')
  await verifyRenderer('4;1', 'f38ba8')
  await verifyRenderer('4;2', 'a6e3a1')
  await verifyRenderer('4;4', '89b4fa')
  await verifyRenderer('4;9', 'f38ba8')
  if (out) {
    await p.screenshot({ path: join(out, engine + '-clear-dark.png') })
    await p.getByRole('button', { name: 'Close settings' }).click()
    f.controls.emit({ type: 'output', session_id: 's',
      data: '\r\n\x1b[1;31mRelease ready\x1b[0m  \x1b[34mDetails\x1b[0m\r\n\x1b[32mChecks passed\x1b[0m\r\n' })
    await verifyRenderer('4;4', '89b4fa')
    await p.screenshot({ path: join(out, engine + '-workspace.png') })
    await screen.screenshot({ path: join(out, engine + '-clear-dark-terminal.png') })
    await screen.click({ button: 'right', position: { x: 45, y: 30 } })
    await p.getByRole('menuitem', { name: 'Terminal colors…' }).click()
  }
  await select.selectOption('Pro')
  await verifyChrome('Pro', 'dark', '#000000', '#6d96b4')
  await select.selectOption('Ocean')
  await verifyChrome('Ocean', 'dark', '#2b66c9')
  await select.selectOption('Homebrew')
  await verifyChrome('Homebrew', 'dark', '#000000', '#6d96b4')
  await verifyBackground('rgb(0, 0, 0)')
  await verifyRenderer('10', '28fe14')
  await verifyRenderer('12', '38fe27')
  await p.getByRole('button', { name: 'Switch to light theme' }).click()
  assert.equal(await select.inputValue(), 'app')
  assert.equal(await p.locator('html').getAttribute('data-theme'), 'light')
  await select.selectOption('Pro')
  await select.selectOption('custom')
  await p.getByLabel('Background', { exact: true }).fill('#161b22')
  await p.getByText('ANSI colors', { exact: true }).click()
  await p.getByLabel('Red', { exact: true }).fill('#e57695')
  await p.getByLabel('Blue', { exact: true }).fill('#95ade3')
  await verifyChrome('custom', 'dark', '#161b22', '#95ade3')
  await verifyBackground('rgb(22, 27, 34)')
  await verifyRenderer('4;1', 'e57695')
  assert.equal(countStarts(), before, 'Recoloring keeps existing PTYs attached')
  assert(await original.evaluate(el => el.isConnected), 'Same xterm screen survives all changes')
  await p.getByText('ANSI colors', { exact: true }).click()
  if (out) await p.screenshot({ path: join(out, engine + '-desktop.png') })
  await select.selectOption('Novel')
  await verifyBackground('rgb(223, 219, 195)')
  await verifyChrome('Novel', 'light', '#dfdbc3', '#30547b')
  if (out) await p.screenshot({ path: join(out, engine + '-novel.png') })
  await select.selectOption('custom')
  assert.equal(await p.getByLabel('Background', { exact: true }).inputValue(), '#161b22')
  await p.reload()
  await screen.waitFor()
  await verifyChrome('custom', 'dark', '#161b22', '#95ade3')
  await verifyBackground('rgb(22, 27, 34)')
  await verifyRenderer('4;1', 'e57695')
  await p.getByRole('button', { name: 'Settings', exact: true }).first().click()
  await p.locator('[data-settings-nav="general-settings"]').click()
  await p.setViewportSize({ width: 800, height: 740 })
  if (out) await p.screenshot({ path: join(out, engine + '-narrow.png') })
  await select.selectOption('app')
  async function verifyAppTheme(theme, rgb) {
    await p.waitForFunction(([scheme, expected]) => {
      const root = document.documentElement
      const preview = document.querySelector('[data-terminal-theme-setting] [role=img]')
      return !root.hasAttribute('data-terminal-profile') && root.dataset.theme === scheme &&
        getComputedStyle(preview).backgroundColor === expected
    }, [theme, rgb])
    await verifyBackground(rgb)
  }
  await verifyAppTheme('light', 'rgb(238, 240, 243)')
  await p.getByRole('button', { name: 'Switch to dark theme' }).click()
  await verifyAppTheme('dark', 'rgb(29, 32, 39)')
  // Reopening the introduction must recolor the actual running terminals too.
  const liveScreen = await screen.elementHandle()
  const startsBeforeWelcome = countStarts()
  await p.getByRole('button', { name: 'Open introduction' }).click()
  await p.getByRole('radio', { name: 'Lagoon', exact: true }).check()
  await verifyBackground('rgb(17, 60, 64)')
  await verifyChrome('Lagoon', 'dark', '#113c40', '#7fe4cf')
  await verifyRenderer('10', 'd5fff9')
  await verifyRenderer('4;4', '7fe4cf')
  await p.getByRole('button', { name: 'Einführung schließen' }).click()
  await p.locator('[data-ive-onboarding]').waitFor({ state: 'detached' })
  assert.equal(countStarts(), startsBeforeWelcome)
  assert.ok(await liveScreen.evaluate(el => el.isConnected))
  assert.deepEqual(f.errors, [])
  await f.context.close()
  // Pause the application bundle to inspect the first paint after an upgrade.
  const legacy = await createTourFixture(browser, {
    storage: { 'ive.terminal-colors.v1': { name: 'Codex · Clear Dark', custom: null } },
  })
  await legacy.page.route('**/assets/*.js', route => route.abort())
  await legacy.page.goto('http://ive-guide.test/')
  assert.equal(await legacy.page.locator('html').getAttribute('data-theme'), 'dark')
  assert.equal(await legacy.page.locator('body').evaluate(el => getComputedStyle(el).backgroundColor), 'rgb(33, 39, 52)')
  await legacy.context.close()
  console.log(engine + ': live settings, renderer colors, two terminals, reload and follow-IVE passed')
} finally {
  await browser.close()
}
