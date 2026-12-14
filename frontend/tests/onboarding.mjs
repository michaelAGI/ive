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
const clean = (f, allowed = []) => {
  assert.deepEqual(f.errors, [])
  assert.deepEqual(f.writes.filter(call => !call.path.startsWith('/settings/') && !allowed.includes(call.path)), [])
  assert.deepEqual(f.data.pty.filter(event => !['hello', 'ping', 'presence_update'].includes(event.action)), [])
  assert.equal(f.data.sessions.length, 0)
}

test('colors and back do not finish onboarding, a trial draft survives a reload without starting a session', async () => {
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
    await button(f, 'Erst ausprobieren').click()
    await next(f)
    await button(f, 'Mini-Spiel').click()
    await button(f, 'Als Entwurf öffnen').click()
    await dialog(f).waitFor({ state: 'detached' })
    await f.page.getByRole('button', { name: 'Agent einrichten' }).waitFor()
    assert.equal(f.data.settings.product_tour_version, '2')
    assert.equal(await f.page.locator('.x-app-shell').evaluate(el => el.inert), false)
    await f.page.reload()
    await f.page.locator('.x-app-shell').waitFor()
    assert.equal(await dialog(f).count(), 0)
    await f.page.getByRole('button', { name: 'Agent einrichten' }).waitFor()
    assert.match(await f.page.locator('[data-home-composer]').inputValue(), /Sterne/)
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
    await button(f, 'Lokalen Login prüfen').waitFor()
    assert.ok(await focused(dialog(f)))
    for (const name of ['Erst ausprobieren', 'Zurück', 'Konten verwalten']) {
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
    await dialog(f).getByRole('button', { name: 'Konten verwalten' }).click()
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
    await button(f, 'Erst ausprobieren').click()
    await next(f)
    await button(f, 'Mini-Spiel').click()
    await button(f, 'Als Entwurf öffnen').click()
    await dialog(f).getByRole('alert').waitFor()
    assert.ok(await focused(button(f, 'Erneut versuchen')))
    assert.equal(await f.page.locator('.ive-project-picker').count(), 0)
    await dialog(f).getByRole('button', { name: 'Ohne Speichern fortfahren' }).click()
    await dialog(f).waitFor({ state: 'detached' })
    await f.page.getByRole('button', { name: 'Agent einrichten' }).waitFor()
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
    assert.equal(await dialog(f).getByRole('button', { name: 'Mit Claude anmelden' }).count(), 0)
    assert.equal(await dialog(f).getByRole('button', { name: 'Konten verwalten' }).count(), 0)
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
    await dialog(f).getByRole('button', { name: 'Konten verwalten' }).scrollIntoViewIfNeeded()
    const box = await dialog(f).getByRole('button', { name: 'Konten verwalten' }).boundingBox()
    assert.ok(box.x >= 0 && box.x + box.width <= 320 && box.y >= 0 && box.y + box.height <= 640)
    await button(f, 'Erst ausprobieren').click()
    await next(f)
    await button(f, 'Website').click()
    assert.ok(await dialog(f).evaluate(el => el.scrollWidth <= el.clientWidth))
    assert.ok(await dialog(f).locator('textarea').evaluate(el => el.scrollHeight <= el.clientHeight + 1))
    for (let i = 0; i < 3; i++) await button(f, 'Zurück').click()
    assert.ok(await choice(f, 'Dusk').isChecked())
    clean(f)
  } finally { await f.context.close() }
})

test('verified Claude browser account, new project and edited starter reach only the requested session', async () => {
  const f = await start({ localStatus: 'signed_out' })
  try {
    await next(f)
    await button(f, 'Lokalen Login prüfen').click()
    await dialog(f).getByText(/Keine lokale Anmeldung/).waitFor()
    await button(f, 'Mit Claude anmelden').click()
    await dialog(f).getByText('Claude ist bereit').waitFor()
    const [account] = f.data.accounts
    assert.equal(account.is_default, false)
    const setup = '/accounts/' + account.id + '/setup-browser'
    assert.deepEqual(f.writes.find(call => call.path === setup).body, { cli_type: 'claude', driver: 'ive' })
    await next(f)
    await dialog(f).getByLabel('Name für deinen neuen Ordner').fill('Meine Website')
    await button(f, 'Ordner anlegen').click()
    const draft = dialog(f).getByLabel('Deine erste Nachricht')
    assert.match(await draft.inputValue(), /Website/)
    const message = 'Baue ein Portfolio mit drei Bildern'
    await draft.fill(message)
    await button(f, 'Mini-Spiel').click()
    assert.match(await draft.inputValue(), /Sterne/)
    await button(f, 'Zurück').click()
    await next(f)
    await button(f, 'Website').click()
    assert.equal(await draft.inputValue(), message)
    await button(f, 'Zum Chat').click()
    const send = f.page.getByRole('button', { name: 'Senden', exact: true })
    await send.waitFor()
    assert.equal(f.data.workspaces.length, 1)
    assert.equal(f.data.workspaces[0].path, '/isolated/ive-tour/Meine Website')
    assert.equal(f.writes.find(c => c.path === '/workspaces').body.new_project_folder, true)
    assert.equal(await f.page.getByLabel('Chat account').inputValue(), account.id)
    assert.equal(await f.page.locator('[data-home-composer]').inputValue(), message)
    clean(f, ['/accounts', setup, '/cli-info/claude/login-status', '/workspaces'])
    await send.click()
    await f.page.getByRole('button', { name: 'Verstanden' }).waitFor()
    assert.equal(f.data.sessions.length, 1)
    const session = f.data.sessions[0]
    assert.equal(session.workspace_id, f.data.workspaces[0].id)
    assert.equal(session.account_id, account.id)
    assert.equal(session.cli_type, 'claude')
    assert.equal(session.name, message)
    assert.match(await f.page.locator('.ive-first-session').innerText(), /Recent chats.*New chat/)
    await f.page.getByRole('button', { name: 'Verstanden' }).click()
    assert.equal(await f.page.locator('.ive-first-session').count(), 0)
    assert.deepEqual(f.errors, [])
  } finally { await f.context.close() }
})

test('Codex can use an existing local login and connect an explicitly chosen folder', async () => {
  const f = await start({ available: { claude: false, codex: true } })
  try {
    await next(f)
    await button(f, 'Mit ChatGPT anmelden').waitFor()
    assert.equal(await button(f, 'Codex').getAttribute('aria-pressed'), 'true')
    await button(f, 'Lokalen Login prüfen').click()
    await next(f)
    await button(f, 'Ordner öffnen').click()
    await button(f, 'Auf dem Computer suchen').click()
    await button(f, 'Projekt verbinden').click()
    assert.match(await dialog(f).locator('textarea').inputValue(), /Ändere noch nichts/)
    await button(f, 'Eigene Idee').click()
    assert.equal(await button(f, 'Zum Chat').isDisabled(), true)
    await dialog(f).locator('textarea').fill('Erkläre die erste Funktion')
    await button(f, 'Zum Chat').click()
    await f.page.getByRole('button', { name: 'Senden', exact: true }).waitFor()
    assert.equal(await f.page.locator('[data-project-target]').inputValue(), f.data.workspaces[0].id)
    assert.equal(f.data.workspaces[0].path, f.data.project.path)
    clean(f, ['/cli-info/codex/login-status', '/browse-folder', '/workspaces'])
  } finally { await f.context.close() }
})

test('a trial draft can finish login without repeating the project step or sending', async () => {
  const f = await start({ storage: { 'ive.experience-mode.v1': { homeDraft: 'Unfertige Frage' } } })
  try {
    await next(f)
    await button(f, 'Erst ausprobieren').click()
    await next(f)
    assert.equal(await dialog(f).locator('textarea').inputValue(), 'Unfertige Frage')
    await button(f, 'Website').click()
    await dialog(f).getByText(/bisherigen Chat-Entwurf/).waitFor()
    await button(f, 'Dein Entwurf').click()
    await button(f, 'Als Entwurf öffnen').click()
    await dialog(f).waitFor({ state: 'detached' })
    await f.page.getByRole('button', { name: 'Agent einrichten' }).waitFor()
    await f.page.locator('[data-home-composer]').fill('Meine geänderte Frage')
    await f.page.getByRole('button', { name: 'Agent einrichten' }).click()
    await button(f, 'Codex').click()
    await button(f, 'Mit ChatGPT anmelden').click()
    await dialog(f).getByText('Codex ist bereit').waitFor()
    await button(f, 'Zurück zum Chat').click()
    await f.page.getByRole('button', { name: 'Senden', exact: true }).waitFor()
    assert.equal(await f.page.locator('[data-home-composer]').inputValue(), 'Meine geänderte Frage')
    assert.equal(f.data.accounts[0].cli_type, 'codex')
    assert.equal(await f.page.getByLabel('Chat account').inputValue(), f.data.accounts[0].id)
    clean(f, ['/accounts', '/accounts/' + f.data.accounts[0].id + '/setup-browser'])
  } finally { await f.context.close() }
})

test('existing folder names are never silently reused, cancellation keeps the guide open', async () => {
  const f = await start({ existingPath: '/isolated/ive-tour/shop', cancelFolder: true })
  try {
    await next(f)
    await button(f, 'Lokalen Login prüfen').click()
    await next(f)
    const name = dialog(f).getByLabel('Name für deinen neuen Ordner')
    await name.fill('../outside')
    await button(f, 'Ordner anlegen').click()
    await dialog(f).getByText(/Schrägstrich/).waitFor()
    assert.equal(f.writes.filter(c => c.path === '/workspaces').length, 0)
    await name.fill('shop')
    await button(f, 'Ordner anlegen').click()
    await dialog(f).getByText(/Diesen Ordner gibt es bereits/).waitFor()
    await button(f, 'Ordner öffnen').click()
    await button(f, 'Ordner wählen').click()
    await button(f, 'Ohne Projekt').click()
    await next(f)
    assert.equal(f.data.workspaces.length, 0)
    clean(f, ['/cli-info/claude/login-status', '/workspaces', '/browse-folder'])
  } finally { await f.context.close() }
})

test('missing tools offer official install help and retry, pending browser login is skippable', async () => {
  const f = await start({ available: { claude: false, codex: false }, holdLogin: true })
  try {
    await next(f)
    assert.equal(await dialog(f).getByRole('link', { name: 'Anleitung öffnen' }).getAttribute('href'), 'https://code.claude.com/docs/en/quickstart')
    f.data.available.claude = true
    await button(f, 'Erneut prüfen').click()
    await button(f, 'Mit Claude anmelden').click()
    await button(f, 'Nicht mehr warten').click()
    await button(f, 'Codex').click()
    assert.match(await dialog(f).getByRole('link').getAttribute('href'), /openai.com/)
    await button(f, 'Erst ausprobieren').click()
    await next(f)
    assert.equal(await button(f, 'Als Entwurf öffnen').isEnabled(), true)
    clean(f, ['/accounts', '/accounts/' + f.data.accounts[0].id + '/setup-browser'])
  } finally { await f.context.close() }
})

test('a failed login retries the same new account and never resets an existing account', async () => {
  const saved = { id: 'existing', name: 'Work', type: 'oauth', cli_type: 'claude', credentials_present: true, credentials_verified_at: '2026-01-02', status: 'active' }
  const f = await start({ accounts: [saved, { ...saved, id: 'other', cli_type: 'codex' }, { ...saved, id: 'old', credentials_present: false }], loginFailure: true })
  try {
    await next(f)
    const account = dialog(f).getByRole('combobox', { name: 'Konto' })
    await button(f, 'Mit Claude anmelden').click()
    await dialog(f).getByRole('alert').waitFor()
    await button(f, 'Mit Claude anmelden').click()
    await dialog(f).getByRole('alert').waitFor()
    assert.equal(f.data.accounts.length, 4)
    assert.deepEqual(f.data.accounts[0], saved)
    assert.equal(await account.locator('option').count(), 2)
    await account.selectOption('existing')
    await dialog(f).getByText('Claude ist bereit').waitFor()
    clean(f, ['/accounts', '/accounts/' + f.data.accounts.at(-1).id + '/setup-browser'])
  } finally { await f.context.close() }
})
