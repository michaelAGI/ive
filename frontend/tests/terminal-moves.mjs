// Terminals in and out: pull a terminal window from outside IVE into the tab
// bar, and drag a tab out of the window to continue it in Terminal.
import assert from 'node:assert/strict'
import { mkdir } from 'node:fs/promises'
import { join } from 'node:path'
import { chromium, webkit } from 'playwright'
import { createTourFixture } from './interactive-onboarding-fixture.mjs'

const engine = process.env.IVE_QA_BROWSER || 'chromium'
const out = process.env.IVE_SHOT_DIR
const browser = await (engine === 'webkit' ? webkit : chromium).launch()
const CLAUDE = '2916a032-e62c-43f3-9f8a-76c97e6742d2'
const shell = (id, name) => ({ id, workspace_id: 'w', name, cli_type: 'shell', session_type: 'shell', status: 'idle', agentState: 'idle', pty_alive: true, archived: 0, tags: [] })
const outside = [
  { id: 'ttys010:201', app: 'Terminal', cwd: '/Users/max/Projekte/shop/web', folder: 'web', kind: 'claude', label: 'Claude Code', movable: true, reason: '', tty: 'ttys010' },
  { id: 'ttys011:301', app: 'iTerm', cwd: '/Users/max/Projekte/api', folder: 'api', kind: 'busy', label: 'node', movable: false, reason: 'node is running here', tty: 'ttys011' },
]
const shot = async (page, name) => {
  if (!out) return
  await mkdir(out, { recursive: true })
  await page.screenshot({ path: join(out, `${engine}-${name}.png`) })
}

try {
  for (const [profile, theme] of [[null, 'light'], ['Codex · Clear Dark', 'dark']]) {
    const tag = profile ? 'clear-dark' : 'app-light'
    const f = await createTourFixture(browser, { theme, width: 1280, height: 800, settings: { product_tour_version: '2' },
      workspaces: [{ id: 'w', name: 'Shop', path: '/Users/max/Projekte/shop' }],
      sessions: [shell('s1', 'Terminal'), shell('s2', 'Build')],
      storage: { 'ive.experience-mode.v1': { mode: 'dev' }, 'ive.terminal-colors.v1': { name: profile || 'app', custom: null },
        'ive.operator-desk': { activeWorkspaceId: 'w', activeSessionId: 's1', openTabs: ['s1', 's2'] } } })
    const p = f.page
    const calls = []
    let listed = outside
    let handOut = { status: 200, json: { ok: true, app: 'Terminal', kind: 'claude' } }
    await p.route('**/api/terminals/outside', (route) => route.fulfill({ json: { terminals: listed } }))
    await p.route('**/api/terminals/outside/adopt', async (route) => {
      const body = route.request().postDataJSON()
      calls.push(['adopt', body.id])
      const session = { ...shell('s3', 'web'), quick: false }
      f.data.sessions.push(session)
      listed = listed.filter((item) => item.id !== body.id)
      await route.fulfill({ status: 201, json: { session, command: `claude --resume ${CLAUDE}`, kind: 'claude', app: 'Terminal' } })
    })
    let handOutDelay = 0
    await p.route('**/api/sessions/*/hand-out', async (route) => {
      calls.push(['hand-out', route.request().url().split('/').at(-2)])
      // The backend answers once Terminal has confirmed (a few seconds for an agent).
      if (handOutDelay) await new Promise((resolve) => setTimeout(resolve, handOutDelay))
      return route.fulfill(handOut)
    })
    await p.goto('http://ive-guide.test/#session-s1')
    const tabs = p.getByRole('tablist', { name: 'Open terminals and sessions' })
    await tabs.getByRole('tab', { name: /Build/ }).waitFor()
    const tabNames = async () => (await tabs.getByRole('tab').allInnerTexts()).map((text) => text.split('\n')[0].trim())

    // The door shows how many terminals outside can come in.
    const door = p.locator('[data-outside-terminals]')
    await p.waitForFunction(() => document.querySelector('[data-outside-terminals]')?.getAttribute('aria-label') === 'Terminals outside IVE, 1 can move in')
    assert.equal(await door.locator('.ive-bell-badge').innerText(), '1')
    await door.click()
    const panel = p.getByRole('dialog', { name: 'Terminals outside IVE' })
    await panel.waitFor()
    assert.equal(await panel.locator('li').count(), 2)
    const stuck = panel.locator('li', { hasText: 'api' })
    assert.match(await stuck.innerText(), /iTerm · node is running here/)
    assert.equal(await stuck.getByRole('button').count(), 0, 'a busy terminal offers no move')
    assert.equal(await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true)
    const box = await panel.boundingBox()
    assert.ok(box.x >= 0 && box.x + box.width <= 1280, 'the list stays on screen')
    await shot(p, `outside-list-${tag}`)
    await p.keyboard.press('Escape')
    await panel.waitFor({ state: 'hidden' })
    assert.equal(await p.evaluate(() => document.activeElement?.hasAttribute('data-outside-terminals')), true)

    // An interrupted drag ends cleanly: Escape mid-drag, or the window closes outside.
    const dragRow = async (name) => {
      const box = (await panel.locator('li', { hasText: name }).boundingBox())
      await p.mouse.move(box.x + 60, box.y + box.height / 2)
      await p.mouse.down()
      await p.mouse.move(box.x + 20, box.y + 140, { steps: 5 })
      await p.locator('.ive-outside-ghost').waitFor()
    }
    await door.click()
    await dragRow('web')
    await p.keyboard.press('Escape')
    await panel.waitFor({ state: 'hidden' })
    await p.locator('.ive-outside-ghost').waitFor({ state: 'detached' })
    await p.mouse.up()
    assert.equal(calls.length, 0, 'nothing moves after Escape')
    await door.click()
    await dragRow('web')
    listed = [outside[1]]
    await p.evaluate(() => window.dispatchEvent(new Event('focus')))      // the list refreshes
    await p.locator('.ive-outside-ghost').waitFor({ state: 'detached' })
    await p.mouse.up()
    assert.equal(calls.length, 0, 'a terminal that closed outside is not adopted')
    listed = outside
    await p.evaluate(() => window.dispatchEvent(new Event('focus')))
    await panel.locator('li', { hasText: 'web' }).waitFor()
    await p.mouse.click(400, 600)
    await panel.waitFor({ state: 'hidden' })

    // Drag the Claude terminal from the list onto the first tab.
    await door.click()
    const row = panel.locator('li', { hasText: 'web' })
    const from = await row.boundingBox()
    const first = await tabs.getByRole('tab', { name: /^Terminal/ }).boundingBox()
    await p.mouse.move(from.x + 60, from.y + from.height / 2)
    await p.mouse.down()
    for (let step = 1; step <= 12; step++) {
      await p.mouse.move(from.x + 60 + (first.x + 8 - from.x - 60) * step / 12, from.y + from.height / 2 + (first.y + first.height / 2 - from.y - from.height / 2) * step / 12)
    }
    const ghost = p.locator('.ive-outside-ghost')
    await ghost.getByText('Release to bring it into IVE').waitFor()
    assert.match(await ghost.innerText(), /Claude Code · web/)
    await p.locator('.ive-terminal-tab.is-drop-before').waitFor()
    await shot(p, `pull-in-drag-${tag}`)
    await p.mouse.up()
    await tabs.getByRole('tab', { name: /^web/ }).waitFor()
    assert.deepEqual(calls, [['adopt', 'ttys010:201']])
    assert.deepEqual(await tabNames(), ['web', 'Terminal', 'Build'], 'the new tab lands where it was dropped')
    assert.equal(await p.locator('[role="tab"][aria-selected="true"]').innerText().then((text) => text.split('\n')[0].trim()), 'web')
    // The backend runs the resume command in the new shell itself (it survives
    // a reload): the browser types nothing, or the command would run twice.
    await p.waitForTimeout(1500)
    assert.deepEqual(f.data.pty.filter((item) => item.action === 'input' && item.session_id === 's3'), [])
    await p.waitForFunction(() => document.querySelector('[data-outside-terminals]')?.getAttribute('aria-label') === 'Terminals outside IVE')

    // Drag the Build tab out of the window: it continues in Terminal.
    const build = await tabs.getByRole('tab', { name: /^Build/ }).boundingBox()
    await p.mouse.move(build.x + build.width / 2, build.y + build.height / 2)
    await p.mouse.down()
    await p.mouse.move(build.x + build.width / 2 + 20, build.y + 40, { steps: 4 })
    await p.mouse.move(1280, 300, { steps: 6 })          // the first point past the window
    await p.getByRole('status').filter({ hasText: 'Release to continue in Terminal' }).waitFor()
    assert.equal(await p.locator('.ive-terminal-tab.is-leaving').count(), 1)
    // The leaving tab is marked, not faded like a reorder drag.
    await p.waitForFunction(() => getComputedStyle(document.querySelector('.ive-terminal-tab.is-leaving')).opacity === '1')
    await shot(p, `hand-out-drag-${tag}`)
    handOutDelay = 900
    await p.mouse.up()
    // While Terminal confirms, the tab stays and says where it is going.
    await p.getByRole('status').filter({ hasText: 'Opening “Build” in Terminal…' }).waitFor()
    assert.equal(await p.locator('.ive-terminal-tab.is-going-out').count(), 1)
    assert.deepEqual(await tabNames(), ['web', 'Terminal', 'Build'])
    await shot(p, `hand-out-pending-${tag}`)
    await p.getByText('“Build” continues in Terminal with its conversation.').waitFor()
    handOutDelay = 0
    assert.equal(await p.locator('.ive-terminal-tab.is-going-out').count(), 0)
    assert.equal(await p.getByRole('status').filter({ hasText: 'in Terminal…' }).count(), 0)
    assert.deepEqual(calls.at(-1), ['hand-out', 's2'])
    assert.deepEqual(await tabNames(), ['web', 'Terminal'])

    // A tab dragged back inside the window is only reordered.
    const term = await tabs.getByRole('tab', { name: /^Terminal/ }).boundingBox()
    const head = await tabs.getByRole('tab', { name: /^web/ }).boundingBox()
    await p.mouse.move(term.x + term.width / 2, term.y + term.height / 2)
    await p.mouse.down()
    await p.mouse.move(1280 + 60, 300, { steps: 6 })
    await p.getByRole('status').filter({ hasText: 'Release to continue in Terminal' }).waitFor()
    await p.mouse.move(head.x + 6, head.y + head.height / 2, { steps: 8 })
    assert.equal(await p.locator('.ive-terminal-tab.is-leaving').count(), 0)
    await p.mouse.up()
    assert.deepEqual(await tabNames(), ['Terminal', 'web'])
    assert.equal(calls.filter(([kind]) => kind === 'hand-out').length, 1)

    // A terminal that cannot move says why and stays.
    handOut = { status: 409, json: { error: 'node is running here. Stop it first, then drag the tab out again.' } }
    const web = await tabs.getByRole('tab', { name: /^web/ }).boundingBox()
    await p.mouse.move(web.x + web.width / 2, web.y + web.height / 2)
    await p.mouse.down()
    await p.mouse.move(-60, 300, { steps: 6 })
    await p.mouse.up()
    await p.getByText('node is running here. Stop it first, then drag the tab out again.').waitFor()
    assert.deepEqual(await tabNames(), ['Terminal', 'web'])

    // The session menu offers the same move without dragging.
    handOut = { status: 200, json: { ok: true, app: 'Terminal', kind: 'shell' } }
    await p.locator('nav, aside').getByText('web', { exact: true }).first().click({ button: 'right' })
    await p.getByRole('menuitem', { name: 'Continue in Terminal' }).click()
    await p.getByText('“web” continues in Terminal.').waitFor()
    assert.deepEqual(calls.at(-1), ['hand-out', 's3'])
    assert.deepEqual(await tabNames(), ['Terminal'])

    // With nothing outside, the list explains both directions.
    listed = []
    await door.click()
    await panel.getByText('No other terminal windows are open.').waitFor()
    await panel.getByText('Drag one into the tab bar. Drag a tab out of this window to continue it in Terminal.').waitFor()
    await shot(p, `outside-empty-${tag}`)
    await p.mouse.click(400, 600)
    await panel.waitFor({ state: 'hidden' })

    assert.deepEqual(f.errors, [])
    await f.context.close()
    console.log(`ok ${engine} ${tag}`)
  }

  // Several Codex in one folder and a conversation IVE cannot tell apart: it
  // still comes in, and Codex's own list asks which conversation continues.
  {
    const f = await createTourFixture(browser, { theme: 'light', width: 1280, height: 800, settings: { product_tour_version: '2' },
      workspaces: [{ id: 'w', name: 'Shop', path: '/Users/max/Projekte/shop' }], sessions: [shell('s1', 'Terminal')],
      storage: { 'ive.experience-mode.v1': { mode: 'dev' }, 'ive.operator-desk': { activeWorkspaceId: 'w', activeSessionId: 's1', openTabs: ['s1'] } } })
    const codex = { id: 'ttys012:401', app: 'Terminal', cwd: '/Users/max/Projekte/shop', folder: 'shop', kind: 'codex', label: 'Codex', movable: true, reason: '', tty: 'ttys012', choose: true }
    let listed = [codex]
    await f.page.route('**/api/terminals/outside', (route) => route.fulfill({ json: { terminals: listed } }))
    await f.page.route('**/api/terminals/outside/adopt', async (route) => {
      const session = { ...shell('s9', 'shop'), quick: false }
      f.data.sessions.push(session)
      listed = []
      await route.fulfill({ status: 201, json: { session, command: 'codex resume', kind: 'codex', app: 'Terminal', choose: true } })
    })
    await f.page.goto('http://ive-guide.test/#session-s1')
    await f.page.locator('[data-outside-terminals]').click()
    const row = f.page.getByRole('dialog', { name: 'Terminals outside IVE' }).locator('li', { hasText: 'Codex · shop' })
    await row.getByText('Terminal · Codex asks which conversation to continue').waitFor()
    await shot(f.page, 'codex-choose')
    await row.getByRole('button', { name: 'Bring Codex in shop into IVE' }).click()
    await f.page.getByRole('tablist', { name: 'Open terminals and sessions' }).getByRole('tab', { name: /^shop/ }).waitFor()
    await f.page.getByText('Codex shows its conversations for this folder. Pick the one to continue.').waitFor()
    assert.deepEqual(f.errors.filter((text) => !text.endsWith('due to access control checks.')), [])
    await f.context.close()
    console.log(`ok ${engine} codex choose`)
  }

  // No tab open at all: the bar still shows its door while a terminal outside can come in.
  {
    const f = await createTourFixture(browser, { theme: 'light', width: 1280, height: 800, settings: { product_tour_version: '2' },
      workspaces: [{ id: 'w', name: 'Shop', path: '/Users/max/Projekte/shop' }], sessions: [],
      storage: { 'ive.experience-mode.v1': { mode: 'dev' }, 'ive.operator-desk': { activeWorkspaceId: 'w', openTabs: [] } } })
    let listed = outside
    await f.page.route('**/api/terminals/outside', (route) => route.fulfill({ json: { terminals: listed } }))
    await f.page.goto('http://ive-guide.test/')
    await f.page.locator('[data-outside-terminals]').click()
    await f.page.getByRole('dialog', { name: 'Terminals outside IVE' }).locator('li', { hasText: 'web' }).waitFor()
    await f.page.keyboard.press('Escape')
    listed = [outside[1]]                                   // nothing movable left: the bar goes
    await f.page.evaluate(() => window.dispatchEvent(new Event('focus')))
    await f.page.locator('[data-terminal-tabs]').waitFor({ state: 'detached' })
    // WebKit's home view logs its first requests as blocked by access control on every build.
    assert.deepEqual(f.errors.filter((text) => !text.endsWith('due to access control checks.')), [])
    await f.context.close()
    console.log(`ok ${engine} empty workspace`)
  }
  console.log(JSON.stringify({ engine, passed: true }))
} finally {
  await browser.close()
}
