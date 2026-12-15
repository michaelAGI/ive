import assert from 'node:assert/strict'
import { test, before, after } from 'node:test'
import { mkdir } from 'node:fs/promises'
import { chromium, webkit } from 'playwright'
import { createTourFixture } from './interactive-onboarding-fixture.mjs'
import { STAR_PROMPT_AFTER_MS, STAR_PROMPT_KEY } from '../src/lib/githubStarPrompt.js'

const engine = process.env.IVE_QA_BROWSER === 'webkit' ? webkit : chromium
const out = process.env.IVE_SHOT_DIR
let browser
before(async () => { browser = await engine.launch(); if (out) await mkdir(out, { recursive: true }) })
after(async () => { await browser?.close() })

async function openSession({ width = 1440, lang = 'en', mode = 'dev', guest = false, onboarding = false, elapsed = STAR_PROMPT_AFTER_MS - 20_000 } = {}) {
  const f = await createTourFixture(browser, {
    width, height: width < 1000 ? 640 : 900, guest, timeout: 5000,
    settings: { ui_language: lang, product_tour_version: onboarding ? '0' : '2' },
    workspaces: [{ id: 'w', name: 'Orbit', path: '/isolated/app' }],
    sessions: [{ id: 's1', workspace_id: 'w', name: 'Fix sign-in', cli_type: 'codex', status: 'idle',
      agentState: 'idle', pty_alive: true, session_type: 'worker', archived: 0, tags: [] }],
    storage: {
      [STAR_PROMPT_KEY]: String(elapsed),
      'ive.onboarding.v2.guest': 'done',
      'ive.experience-mode.v1': { mode },
      'ive.terminal-colors.v1': { name: lang === 'de' ? 'Codex · Clear Dark' : 'app', custom: null },
      'ive.operator-desk': { activeWorkspaceId: 'w', activeSessionId: 's1', openTabs: ['s1'], showHome: false, sessionFocus: true },
    },
  })
  const p = f.page
  await p.goto('http://ive-guide.test/#session-s1')
  await p.locator(width < 768 ? '[data-phone-session-head]' : '[data-notification-bell]:visible').waitFor()
  await p.waitForFunction(() => !document.querySelector('[data-connection-notice]'))
  await p.clock.install()
  return f
}

for (const options of [{ width: 1440, lang: 'en', mode: 'dev' }, { width: 900, lang: 'de', mode: 'chat' }]) {
  test(`one optional GitHub notice in ${options.mode}, ${options.lang}, ${options.width}px`, async () => {
    const f = await openSession(options)
    const p = f.page
    try {
      const notice = p.locator('.ive-notice--star')
      const link = notice.getByRole('link', { name: options.lang === 'en' ? 'Star IVE on GitHub' : 'Stern auf GitHub geben' })
      const filter = p.locator('.ive-sidebar-filter input')
      await filter.click()
      await p.clock.fastForward(18_000)
      await filter.press('F')
      assert.equal(await notice.count(), 0)
      await p.clock.fastForward(2_100)
      await filter.press('i')
      await p.clock.fastForward(2_000)
      await filter.press('x')
      await p.clock.fastForward(2_000)
      assert.equal(await notice.count(), 0, 'wait for typing to stop')
      await p.clock.fastForward(1_100)
      await link.waitFor()
      assert.equal(await filter.evaluate(el => document.activeElement === el), true)
      assert.equal(await filter.inputValue(), 'Fix')
      assert.equal(await p.evaluate(k => localStorage.getItem(k), STAR_PROMPT_KEY), 'shown')
      assert.equal(await link.getAttribute('href'), 'https://github.com/michaelAGI/ive')
      assert.equal(await link.getAttribute('target'), '_blank')
      assert.equal(await link.getAttribute('rel'), 'noopener noreferrer')
      assert.equal(await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true)
      assert.equal(await notice.evaluate(el => el.scrollWidth <= el.clientWidth && el.getBoundingClientRect().right <= innerWidth), true)
      assert.equal(f.unexpected.filter(r => r.url?.includes('github.com')).length, 0)
      if (out) await p.screenshot({ path: `${out}/${engine.name()}-star-${options.lang}.png` })

      if (options.lang === 'de') {
        await notice.getByRole('button', { name: 'Hinweis zum GitHub-Stern schließen' }).click()
      } else {
        await p.clock.fastForward(15_100)
        await notice.waitFor({ state: 'hidden' })
        const bell = p.getByRole('button', { name: 'Notifications', exact: true })
        await bell.click()
        await link.waitFor()
        const opened = f.context.waitForEvent('page', { timeout: 5000 })
        // The isolated fixture blocks every external request, including this click.
        await link.click()
        const popup = await opened
        await popup.waitForURL('https://github.com/michaelAGI/ive')
        await popup.close()
        assert.equal(f.unexpected.filter(r => r.url === 'https://github.com/michaelAGI/ive' && r.method === 'GET').length, 1)
      }
      await notice.waitFor({ state: 'detached' })
      await p.reload()
      await filter.waitFor()
      await filter.click()
      await p.clock.fastForward(30_000)
      await filter.press('Space')
      await p.clock.fastForward(4_000)
      assert.equal(await notice.count(), 0)
      assert.deepEqual(f.errors, [])
    } finally { await f.context.close() }
  })
}

test('work survives a reload, skips idle time and waits for the notification center to close', async () => {
  const f = await openSession({ elapsed: 0 })
  const p = f.page
  const progress = () => p.evaluate(key => localStorage.getItem(key), STAR_PROMPT_KEY)
  const work = async () => {
    await p.locator('.ive-sidebar-filter input').click()
    for (let i = 0; i < 20; i++) {
      await p.clock.fastForward(30_000)
      await p.keyboard.press('Shift')
    }
  }
  try {
    await work()
    assert.ok(Number(await progress()) >= 600_000 && Number(await progress()) < 610_000)
    await p.reload()
    await p.locator('[data-notification-bell]:visible').waitFor()
    await p.waitForFunction(() => !document.querySelector('[data-connection-notice]'))
    await p.clock.fastForward(3_600_000)
    assert.equal(await p.locator('.ive-notice--star').count(), 0)
    await work()
    await p.locator('[data-notification-bell]:visible').click()
    await p.clock.fastForward(4_000)
    assert.equal(await progress(), String(STAR_PROMPT_AFTER_MS))
    assert.equal(await p.locator('.ive-notice--star').count(), 0)
    await p.keyboard.press('Escape')
    await p.clock.fastForward(3_100)
    await p.locator('.ive-notice--star').waitFor()
    assert.equal(await progress(), 'shown')
    assert.equal(f.unexpected.filter(r => r.url?.includes('github.com')).length, 0)
  } finally { await f.context.close() }
})

test('no star request on phones, for guests, or during onboarding', async () => {
  for (const options of [{ width: 390 }, { guest: true }, { onboarding: true }]) {
    const f = await openSession(options)
    try {
      const p = f.page
      if (options.onboarding) await p.locator('[data-ive-onboarding]').waitFor()
      await p.keyboard.press('Shift')
      await p.clock.fastForward(30_000)
      await p.keyboard.press('Shift')
      await p.clock.fastForward(4_000)
      assert.equal(await p.locator('.ive-notice--star').count(), 0)
      assert.equal(await p.evaluate(k => localStorage.getItem(k), STAR_PROMPT_KEY), String(STAR_PROMPT_AFTER_MS - 20_000))
    } finally { await f.context.close() }
  }
})
