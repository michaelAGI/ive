import assert from 'node:assert/strict'
import { test, before, after } from 'node:test'
import { mkdir } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { chromium, webkit } from 'playwright'
import { createTourFixture } from './interactive-onboarding-fixture.mjs'
import { PRESETS } from '../src/lib/terminalPalettes.js'
import { terminalChrome } from '../src/lib/terminalChrome.js'

let browser
const engine = process.env.IVE_QA_BROWSER === 'webkit' ? webkit : chromium
const pictures = process.env.IVE_SHOT_DIR || fileURLToPath(new URL('../../review/welcome/', import.meta.url))
before(async () => { await mkdir(pictures, { recursive: true }); browser = await engine.launch({ headless: true }) })
after(async () => { await browser?.close() })
const dialog = f => f.page.locator('[data-ive-onboarding]').getByRole('dialog')
const button = (f, name) => dialog(f).getByRole('button', { name, exact: true })
const choice = (f, name) => dialog(f).getByRole('radio', { name, exact: true })
const focused = locator => locator.evaluate(el => el === document.activeElement)
const next = async f => {
  await button(f, 'Weiter').click()
  await button(f, 'Zurück').waitFor()
}
const start = async (options = {}) => {
  const f = await createTourFixture(browser, options)
  f.page.setDefaultTimeout(8000)
  await f.page.getByRole('dialog', { name: 'Willkommen bei IVE', exact: true }).waitFor()
  return f
}
const clean = f => {
  assert.deepEqual(f.errors, [])
  assert.ok(!f.writes.some(call => !call.path.startsWith('/settings/')), 'Welcome never starts sessions, tasks or model calls')
}

test('colors and back do not finish onboarding, opening a project does and stays dismissed after reload', async () => {
  const f = await start()
  try {
    assert.equal(f.writes.length, 0)
    assert.ok(await choice(f, 'Hell').isChecked())
    assert.equal(await f.page.evaluate(() => localStorage.getItem('ive.terminal-colors.v1')), null)
    await f.page.screenshot({ path: `${pictures}/${engine.name()}-desktop.png` })
    await choice(f, 'Blossom').check()
    await next(f)
    assert.equal(await dialog(f).locator('li').count(), 4)
    assert.equal(await f.page.locator('html').getAttribute('data-terminal-profile'), 'Blossom')
    await button(f, 'Zurück').click()
    assert.ok(await choice(f, 'Blossom').isChecked())
    await next(f)
    assert.equal(f.writes.length, 0)
    await dialog(f).getByRole('button', { name: 'Projekt öffnen', exact: true }).click()
    await dialog(f).waitFor({ state: 'detached' })
    await f.page.locator('.ive-project-picker').waitFor()
    assert.equal(f.data.settings.product_tour_version, '2')
    assert.equal(await f.page.locator('.x-app-shell').evaluate(el => el.inert), false)
    await f.page.reload()
    await f.page.locator('.x-app-shell').waitFor()
    assert.equal(await dialog(f).count(), 0)
    assert.equal(await f.page.locator('html').getAttribute('data-terminal-profile'), 'Blossom')
    clean(f)
  } finally { await f.context.close() }
})

test('keyboard focus stays inside, Escape dismisses, and help reopens the introduction', async () => {
  const f = await start()
  try {
    assert.ok(await focused(button(f, 'Weiter')))
    assert.equal(await f.page.locator('.x-app-shell').evaluate(el => el.inert), true)
    await f.page.keyboard.press('Shift+Tab')
    assert.ok(await focused(choice(f, 'Hell')))
    await f.page.keyboard.press('ArrowRight')
    assert.ok(await choice(f, 'Dunkel').isChecked())
    assert.equal(await f.page.locator('html').getAttribute('data-theme'), 'dark')
    await f.page.keyboard.press('Shift+Tab')
    assert.ok(await focused(button(f, 'Einführung schließen')))
    await f.page.keyboard.press('Shift+Tab')
    assert.ok(await focused(button(f, 'Weiter')))
    await f.page.keyboard.press('Enter')
    assert.ok(await focused(button(f, 'Projekt öffnen')))
    for (const name of ['Zurück', 'Deckel-zu-Modus', 'KI einrichten', 'Einführung schließen', 'Projekt öffnen']) {
      await f.page.keyboard.press('Shift+Tab')
      assert.ok(await focused(button(f, name)), name)
    }
    await f.page.keyboard.press('Escape')
    await dialog(f).waitFor({ state: 'detached' })
    assert.equal(await f.page.locator('.x-app-shell').evaluate(el => el.inert), false)
    await f.page.keyboard.press('?')
    await f.page.getByRole('button', { name: 'Introduction' }).click()
    await dialog(f).waitFor()
    assert.ok(await choice(f, 'Dunkel').isChecked())
    clean(f)
  } finally { await f.context.close() }
})

test('every profile colors the live terminal preview and workspace without starting a session', async () => {
  const f = await start({ settings: { owner_name: 'Kim' } })
  try {
    assert.match(await dialog(f).locator('.ive-welcome-prompt').innerText(), /Hallo, Kim!/)
    assert.equal(await dialog(f).getByRole('radio').count(), Object.keys(PRESETS).length + 4)
    for (const [name, palette] of Object.entries(PRESETS)) {
      await choice(f, name).check()
      const { bg, accent } = terminalChrome(palette)
      await f.page.waitForFunction(({ bg, accent, name, foreground }) => {
        const root = document.documentElement
        const rgb = hex => 'rgb(' + hex.slice(1).match(/../g).map(c => parseInt(c, 16)).join(', ') + ')'
        const prompt = getComputedStyle(document.querySelector('.ive-welcome-prompt'))
        return root.dataset.terminalProfile === name && getComputedStyle(document.body).backgroundColor === rgb(bg) &&
          prompt.backgroundColor === rgb(bg) && prompt.color === rgb(foreground) &&
          getComputedStyle(document.querySelector('.ive-welcome-primary')).backgroundColor === rgb(accent)
      }, { bg, accent, name, foreground: palette.foreground })
      assert.equal(await dialog(f).getByRole('radio', { checked: true }).count(), 1)
    }
    assert.equal(f.writes.length, 0)
    await choice(f, 'System').check()
    for (const colorScheme of ['dark', 'light']) {
      await f.page.emulateMedia({ colorScheme })
      await f.page.waitForFunction(scheme => document.documentElement.dataset.theme === scheme, colorScheme)
      assert.ok(await choice(f, 'System').isChecked())
    }
    await f.page.reload()
    await dialog(f).waitFor()
    assert.ok(await choice(f, 'System').isChecked())
    assert.equal(f.writes.length, 0)
    clean(f)
  } finally { await f.context.close() }
})

test('custom colors survive profile switches, close, reload and reopening from Settings', async () => {
  const existing = { name: 'custom', custom: { ...PRESETS.Dusk, background: '#241a2d' } }
  const f = await start({ storage: { 'ive.terminal-colors.v1': existing } })
  try {
    const color = label => dialog(f).getByLabel(label, { exact: true })
    assert.ok(await choice(f, 'Eigene').isChecked())
    assert.equal(await color('Hintergrund').inputValue(), existing.custom.background)
    await color('Hintergrund').fill('#231c4e')
    await color('Text').fill('#231c4e')
    await dialog(f).getByRole('status').waitFor()
    await color('Text').fill('#fff0fa')
    await color('Akzent').fill('#ffabdd')
    assert.equal(await dialog(f).getByRole('status').count(), 0)
    await choice(f, 'Hell').check()
    await choice(f, 'Eigene').check()
    assert.equal(await color('Hintergrund').inputValue(), '#231c4e')
    assert.equal(await color('Text').inputValue(), '#fff0fa')
    assert.equal(await color('Akzent').inputValue(), '#ffabdd')
    await choice(f, 'Eigene').focus()
    for (const label of ['Hintergrund', 'Text', 'Akzent']) {
      await f.page.keyboard.press('Tab')
      assert.ok(await focused(color(label)), label)
    }
    await f.page.keyboard.press('Tab')
    assert.ok(await focused(button(f, 'Weiter')))
    await button(f, 'Einführung schließen').click()
    await dialog(f).waitFor({ state: 'detached' })
    await f.page.reload()
    await f.page.getByRole('button', { name: 'Settings', exact: true }).first().click()
    await f.page.locator('[data-settings-nav="general-settings"]').click()
    assert.equal(await f.page.getByLabel('Terminal colors', { exact: true }).inputValue(), 'custom')
    assert.equal(await f.page.getByLabel('Background', { exact: true }).inputValue(), '#231c4e')
    await f.page.getByRole('button', { name: 'Open introduction' }).click()
    assert.ok(await choice(f, 'Eigene').isChecked())
    assert.equal(await color('Akzent').inputValue(), '#ffabdd')
    const saved = await f.page.evaluate(() => JSON.parse(localStorage.getItem('ive.terminal-colors.v1')))
    assert.deepEqual(saved.custom, { ...existing.custom, background: '#231c4e', foreground: '#fff0fa', blue: '#ffabdd' })
    clean(f)
  } finally { await f.context.close() }
})

test('account action opens existing account settings', async () => {
  const f = await start()
  try {
    await next(f)
    await dialog(f).getByRole('button', { name: 'KI einrichten' }).click()
    await dialog(f).waitFor({ state: 'detached' })
    await f.page.getByRole('dialog').waitFor()
    assert.match(await f.page.getByRole('dialog').innerText(), /Account|Kont|Connect/i)
    clean(f)
  } finally { await f.context.close() }
})

test('save failure keeps the chosen destination available for local-only continuation', async () => {
  const f = await start({ failSave: true })
  try {
    await choice(f, 'Dusk').check()
    await next(f)
    await dialog(f).getByRole('button', { name: 'Projekt öffnen', exact: true }).click()
    await dialog(f).getByRole('alert').waitFor()
    assert.ok(await focused(button(f, 'Erneut versuchen')))
    assert.equal(await f.page.locator('.ive-project-picker').count(), 0)
    await dialog(f).getByRole('button', { name: 'Ohne Speichern fortfahren' }).click()
    await dialog(f).waitFor({ state: 'detached' })
    await f.page.locator('.ive-project-picker').waitFor()
    assert.equal(await f.page.locator('html').getAttribute('data-terminal-profile'), 'Dusk')
    clean(f)
  } finally { await f.context.close() }
})

test('guest sees shared-access guidance and never writes owner settings', async () => {
  const f = await start({ guest: true })
  try {
    await choice(f, 'Matcha').check()
    await next(f)
    assert.equal(await f.page.locator('html').getAttribute('data-terminal-profile'), 'Matcha')
    assert.equal(await dialog(f).getByRole('button', { name: 'Projekt öffnen' }).count(), 0)
    assert.equal(await dialog(f).getByRole('button', { name: 'KI einrichten' }).count(), 0)
    await dialog(f).getByRole('button', { name: 'Zur Übersicht' }).click()
    await dialog(f).waitFor({ state: 'detached' })
    assert.deepEqual(f.writes, [])
    clean(f)
  } finally { await f.context.close() }
})

for (const theme of ['light', 'dark']) test(`320px ${theme} layout keeps every action reachable`, async () => {
  const f = await start({ viewport: { width: 320, height: 640 }, theme, touch: true })
  try {
    assert.ok(await choice(f, theme === 'light' ? 'Hell' : 'Dunkel').isChecked())
    assert.equal(await f.page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true)
    assert.ok(await dialog(f).evaluate(el => el.scrollWidth <= el.clientWidth && el.scrollTop === 0))
    await f.page.screenshot({ path: `${pictures}/${engine.name()}-mobile-${theme}.png` })
    await choice(f, 'Dusk').tap()
    assert.ok(await choice(f, 'Dusk').isChecked())
    await next(f)
    assert.ok(await dialog(f).evaluate(el => el.scrollWidth <= el.clientWidth && el.scrollTop === 0))
    await dialog(f).getByRole('button', { name: 'KI einrichten' }).scrollIntoViewIfNeeded()
    const box = await dialog(f).getByRole('button', { name: 'KI einrichten' }).boundingBox()
    assert.ok(box.x >= 0 && box.x + box.width <= 320 && box.y >= 0 && box.y + box.height <= 640)
    await button(f, 'Zurück').click()
    assert.ok(await choice(f, 'Dusk').isChecked())
    clean(f)
  } finally { await f.context.close() }
})
