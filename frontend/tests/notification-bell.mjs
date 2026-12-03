// Notices leave the screen after a few seconds and wait under the bell.
import assert from 'node:assert/strict'
import { mkdir } from 'node:fs/promises'
import { join } from 'node:path'
import { chromium, webkit } from 'playwright'
import { createTourFixture } from './interactive-onboarding-fixture.mjs'

const engine = process.env.IVE_QA_BROWSER || 'chromium'
const out = process.env.IVE_SHOT_DIR
const browser = await (engine === 'webkit' ? webkit : chromium).launch()
const sessions = [{ id: 's1', workspace_id: 'w', name: 'Fix sign-in', cli_type: 'codex', model: 'gpt-6-astra', permission_mode: 'auto', status: 'idle', agentState: 'idle', pty_alive: true, session_type: 'worker', archived: 0, tags: [] }]
const shot = async (page, name) => {
  if (!out) return
  await mkdir(out, { recursive: true })
  await page.screenshot({ path: join(out, `${engine}-${name}.png`) })
}

try {
  for (const [width, profile] of [[1440, null], [1440, 'Codex · Clear Dark'], [390, 'Novel']]) {
    const tag = `${profile ? profile.replace(/\W+/g, '-').toLowerCase() : 'app'}-${width}`
    const f = await createTourFixture(browser, { theme: 'light', width, height: 900, settings: { product_tour_version: '2' },
      workspaces: [{ id: 'w', name: 'Orbit', path: '/isolated/app' }], sessions,
      storage: { 'ive.experience-mode.v1': { mode: 'dev' }, 'ive.terminal-colors.v1': { name: profile || 'app', custom: null },
        'ive.operator-desk': { activeWorkspaceId: 'w', activeSessionId: 's1', openTabs: ['s1'], showHome: width < 600 } } })
    const p = f.page
    p.setDefaultTimeout(10000)
    await p.goto('http://ive-guide.test/' + (width < 600 ? '' : '#session-s1'))
    const bell = p.locator('[data-notification-bell]:visible')
    await bell.waitFor()
    assert.equal(await bell.getAttribute('aria-label'), 'Notifications')
    // WebKit's phone home view cuts off its first requests on every build;
    // they are reported as access-control errors before the bell is used.
    const afterLoad = f.errors.length
    await p.clock.install()

    f.controls.emit({ type: 'hooks_notice', session_id: 's1', reason: 'fixture-warning', message: 'Codex could not reach the review service.' })
    f.controls.emit({ type: 'account_switched', session_id: 's1', old_account_name: 'Old account', new_account_name: 'Verified account' })
    const region = p.getByRole('region', { name: 'Notifications', exact: true })
    await region.getByRole('article').nth(1).waitFor()
    await shot(p, `toasts-${tag}`)

    // Short news leaves first, the warning a little later; both stay under the bell.
    await p.clock.fastForward(8001)
    await p.getByRole('article', { name: 'info notification', exact: true }).waitFor({ state: 'hidden' })
    assert.equal(await region.getByRole('article').count(), 1)
    await p.clock.fastForward(4001)
    await region.waitFor({ state: 'hidden' })
    await p.waitForFunction(() => document.querySelector('[data-notification-bell]:not([hidden])')?.getAttribute('aria-label') === 'Notifications, 1 waiting'
      || [...document.querySelectorAll('[data-notification-bell]')].some((el) => el.getAttribute('aria-label') === 'Notifications, 1 waiting'))
    await shot(p, `bell-badge-${tag}`)

    await bell.click()
    const center = p.getByRole('dialog', { name: 'Notifications', exact: true })
    await center.waitFor()
    assert.equal(await center.getByRole('article').count(), 2)
    assert.equal(await bell.getAttribute('aria-label'), 'Notifications', 'opening the bell clears the badge')
    assert.equal(await bell.getAttribute('aria-expanded'), 'true')
    assert.equal(await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true)
    const box = await center.boundingBox()
    assert.ok(box.x >= 0 && box.x + box.width <= width, 'bell panel stays on screen')
    if (profile) {
      const palette = await center.evaluate((el) => {
        const style = getComputedStyle(el), root = getComputedStyle(document.documentElement)
        return ['--x-ink', '--x-surface', '--x-accent'].every((key) => style.getPropertyValue(key) === root.getPropertyValue(key))
      })
      assert.ok(palette, 'bell panel uses the terminal profile')
    }
    // Nothing in the bell times out while it is open.
    await p.clock.fastForward(60000)
    assert.equal(await center.getByRole('article').count(), 2)
    await shot(p, `bell-open-${tag}`)

    await center.getByRole('button', { name: 'Dismiss notification' }).first().click()
    assert.equal(await center.getByRole('article').count(), 1)
    await center.getByRole('button', { name: 'Clear all', exact: true }).click()
    await center.getByText('No notifications', { exact: true }).waitFor()
    await p.keyboard.press('Escape')
    await center.waitFor({ state: 'hidden' })
    assert.equal(await p.evaluate(() => document.activeElement?.hasAttribute('data-notification-bell')), true, 'Escape returns focus to the bell')

    // A click outside closes the bell; a new notice arriving meanwhile shows on screen again.
    await bell.click()
    await center.waitFor()
    await p.mouse.click(width / 2, 600)
    await center.waitFor({ state: 'hidden' })
    f.controls.emit({ type: 'account_switched', session_id: 's1', old_account_name: 'A', new_account_name: 'B' })
    await region.getByRole('article').waitFor()

    // Notices already under the bell do not pop up again after a reload.
    await p.clock.fastForward(8001)
    await region.waitFor({ state: 'hidden' })
    f.controls.emit({ type: 'hooks_notice', session_id: 's1', reason: 'fixture-reload', message: 'Second warning.' })
    await region.getByRole('article').waitFor()
    await p.clock.fastForward(12001)
    await region.waitFor({ state: 'hidden' })
    const beforeReload = f.errors.length
    await p.reload()
    await bell.waitFor()
    await p.waitForTimeout(300)
    assert.equal(await region.count(), 0, 'shelved notices stay under the bell after a reload')
    assert.equal(await bell.getAttribute('aria-label'), 'Notifications, 1 waiting')

    // WebKit reports requests cut off by the reload as access-control errors.
    assert.deepEqual(f.errors.filter((e, i) => i >= afterLoad && (i < beforeReload || !/due to access control checks/.test(e))), [])
    assert.ok(f.errors.slice(0, afterLoad).every((e) => /due to access control checks/.test(e)), f.errors.join('\n'))
    await f.context.close()
    console.log(`ok ${engine} ${tag}`)
  }
  console.log(JSON.stringify({ engine, passed: true }))
} finally {
  await browser.close()
}
