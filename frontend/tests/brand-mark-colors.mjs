// The IVE mark in the sidebar head takes the terminal profile's colors like the
// rest of the chrome and changes with it live. The app theme keeps the mark's
// own colors in light and dark.
// Run against the built UI: npm run build && node tests/brand-mark-colors.mjs
// (IVE_QA_BROWSER=webkit for WebKit, IVE_SHOT_DIR=<dir> to save screenshots)
import assert from 'node:assert/strict'
import { mkdir } from 'node:fs/promises'
import { join } from 'node:path'
import { chromium, webkit } from 'playwright'
import { createTourFixture } from './interactive-onboarding-fixture.mjs'
import { terminalChrome } from '../src/lib/terminalChrome.js'
import { profileColors } from '../src/lib/terminalProfiles.js'

const engine = process.env.IVE_QA_BROWSER || 'chromium'
const out = process.env.IVE_SHOT_DIR
if (out) await mkdir(out, { recursive: true })
const browser = await (engine === 'webkit' ? webkit : chromium).launch()

const ORIGINAL = {
  light: { chevron: '#8fa6da', stem: '#0e1014', cursor: '#1647ff' },
  dark: { chevron: '#3c5aa1', stem: '#f4f6fa', cursor: '#1647ff' },
}
const channels = hex => [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16))
const mix = (base, other, amount) => '#' + channels(base).map((value, i) =>
  Math.round(value + (channels(other)[i] - value) * amount).toString(16).padStart(2, '0')).join('')
function profileMark(name) {
  const { bg, ink, accent } = terminalChrome(profileColors({ name }))
  return { chevron: mix(bg, accent, 0.55), stem: ink, cursor: accent }
}
const near = (a, b) => channels(a).every((value, i) => Math.abs(value - channels(b)[i]) <= 1)

// Fills of the visible mark as #rrggbb, plus the root tokens they should use.
// color-mix() computes to color(srgb …) in some engines, plain colors to rgb().
const readMark = page => page.evaluate(() => {
  const hex = value => {
    const rgb = value.match(/^rgba?\((\d+),\s*(\d+),\s*(\d+)/)
    const srgb = value.match(/^color\(srgb ([\d.e-]+) ([\d.e-]+) ([\d.e-]+)/)
    const parts = rgb ? rgb.slice(1).map(Number) : srgb ? srgb.slice(1).map(n => Math.round(Number(n) * 255)) : null
    return parts ? '#' + parts.map(n => n.toString(16).padStart(2, '0')).join('') : value
  }
  // A fresh probe per token: reduced motion still runs a 0.01 ms transition,
  // so a reused element would report the previous color.
  const token = key => {
    const probe = document.createElement('i')
    probe.style.color = getComputedStyle(document.documentElement).getPropertyValue('--x-' + key)
    document.body.append(probe)
    const color = hex(getComputedStyle(probe).color)
    probe.remove()
    return color
  }
  const marks = [...document.querySelectorAll('[data-ive-mark]')].filter(el => el.getBoundingClientRect().width > 0)
  const mark = marks[0]
  const box = mark?.getBoundingClientRect()
  const fill = selector => [...mark.querySelectorAll(selector)].map(el => hex(getComputedStyle(el).fill))
  const result = mark && {
    visible: marks.length, size: [Math.round(box.width), Math.round(box.height)],
    chevron: fill('.ive-mark-chevron rect'), stem: fill('.ive-mark-stem')[0], cursor: fill('.ive-mark-cursor')[0],
    sidebar: hex(getComputedStyle(mark.closest('.x-sidebar')).backgroundColor),
    tokens: { bg: token('bg'), ink: token('ink'), accent: token('accent') },
    profile: document.documentElement.dataset.terminalProfile || 'app', theme: document.documentElement.dataset.theme,
  }
  return result
})

async function expectMark(page, label, { profile, theme }) {
  const expected = profile === 'app' ? ORIGINAL[theme] : profileMark(profile)
  let actual
  for (let attempt = 0; attempt < 40; attempt++) {
    actual = await readMark(page)
    if (actual && actual.profile === profile && actual.theme === theme && actual.chevron.every(c => near(c, expected.chevron)) &&
      actual.stem === expected.stem && actual.cursor === expected.cursor) break
    await page.waitForTimeout(100)
  }
  assert.ok(actual, `${label}: the mark is on screen`)
  assert.equal(actual.visible, 1, `${label}: one mark, not a light and a dark copy`)
  assert.deepEqual(actual.size, [20, 20], `${label}: mark size`)
  assert.equal(actual.profile, profile, `${label}: active profile`)
  assert.equal(actual.theme, theme, `${label}: resolved scheme`)
  assert.equal(actual.stem, expected.stem, `${label}: stem`)
  assert.equal(actual.cursor, expected.cursor, `${label}: cursor block`)
  for (const chevron of actual.chevron) assert.ok(near(chevron, expected.chevron), `${label}: chevron ${chevron}, expected ${expected.chevron}`)
  if (profile !== 'app') {
    // The profile's own tokens, as the page resolved them.
    assert.equal(actual.stem, actual.tokens.ink, `${label}: stem is --x-ink`)
    assert.equal(actual.cursor, actual.tokens.accent, `${label}: cursor block is --x-accent`)
    assert.equal(actual.sidebar, actual.tokens.bg, `${label}: the chevron is mixed against the sidebar's own background`)
    assert.ok(near(actual.chevron[0], mix(actual.tokens.bg, actual.tokens.accent, 0.55)), `${label}: chevron is --x-accent softened toward --x-bg`)
  }
  console.log(`ok ${engine} ${label}: chevron ${actual.chevron[0]}, stem ${actual.stem}, cursor ${actual.cursor}`)
}

const shot = async (page, name, width) => {
  if (!out) return
  await page.mouse.move(width - 1, 1)
  await page.screenshot({ path: join(out, `${engine}-${name}-${width}.png`), clip: { x: 0, y: 0, width, height: width < 600 ? 260 : 160 } })
}

const sessions = [{ id: 's', workspace_id: 'w', name: 'Fix sign-in', cli_type: 'claude', model: 'sonnet',
  status: 'idle', pty_alive: true, session_type: 'worker', tags: [] }]
const open = async (width, theme, profile) => {
  const f = await createTourFixture(browser, {
    theme, width, height: width < 600 ? 844 : 900, settings: { product_tour_version: '2' },
    workspaces: [{ id: 'w', name: 'Website', path: '/isolated/website' }], sessions,
    storage: { 'ive.experience-mode.v1': { mode: 'dev' }, 'ive.terminal-colors.v1': { name: profile, custom: null },
      'ive.operator-desk': { activeWorkspaceId: 'w', activeSessionId: 's', openTabs: ['s'], showHome: width < 600 } },
  })
  f.page.setDefaultTimeout(10000)
  await f.page.goto('http://ive-guide.test/' + (width < 600 ? '' : '#session-s'))
  if (width < 600) {
    // On phones the sidebar, and with it the mark, lives in the drawer.
    await f.page.getByRole('button', { name: 'Open sidebar' }).click()
  }
  await f.page.locator('.x-sidebar [data-ive-mark]').waitFor()
  return f
}

try {
  // Desktop: switch live through Settings, the way a person does.
  const f = await open(1440, 'light', 'app')
  const p = f.page
  await expectMark(p, 'app light', { profile: 'app', theme: 'light' })
  await shot(p, 'app-light', 1440)
  const choose = async (name) => {
    await p.getByRole('button', { name: 'Settings', exact: true }).first().click()
    await p.locator('[data-settings-nav="general-settings"]').click()
    await p.getByLabel('Terminal colors', { exact: true }).selectOption(name)
    await p.getByRole('button', { name: 'Close settings' }).click()
  }
  await choose('Codex · Clear Dark')
  await expectMark(p, 'app light → Codex · Clear Dark', { profile: 'Codex · Clear Dark', theme: 'dark' })
  await shot(p, 'clear-dark', 1440)
  await choose('Novel')
  await expectMark(p, 'Clear Dark → Novel', { profile: 'Novel', theme: 'light' })
  await shot(p, 'novel', 1440)
  await choose('Homebrew')
  await expectMark(p, 'Novel → Homebrew', { profile: 'Homebrew', theme: 'dark' })
  await choose('app')
  await expectMark(p, 'back to the app theme', { profile: 'app', theme: 'light' })
  await p.getByRole('button', { name: 'Settings', exact: true }).first().click()
  await p.locator('[data-settings-nav="general-settings"]').click()
  await p.getByRole('button', { name: 'Switch to dark theme' }).first().click()
  await p.getByRole('button', { name: 'Close settings' }).click()
  await expectMark(p, 'app dark', { profile: 'app', theme: 'dark' })
  await shot(p, 'app-dark', 1440)
  // A saved profile is in place on the first paint after a reload.
  await choose('Novel')
  await p.reload()
  await p.locator('.x-sidebar [data-ive-mark]').waitFor()
  await expectMark(p, 'Novel after reload', { profile: 'Novel', theme: 'light' })
  assert.deepEqual(f.errors, [])
  await f.context.close()

  // Phone: the drawer shows the same mark.
  for (const [theme, profile, scheme] of [['light', 'app', 'light'], ['dark', 'app', 'dark'], ['light', 'Codex · Clear Dark', 'dark'], ['light', 'Novel', 'light']]) {
    const phone = await open(390, theme, profile)
    const label = profile === 'app' ? `app ${theme}` : profile
    await expectMark(phone.page, `390 ${label}`, { profile, theme: scheme })
    await shot(phone.page, profile === 'app' ? `app-${theme}` : profile.replace(/\W+/g, '-').replace(/^-|-$/g, '').toLowerCase(), 390)
    assert.ok(phone.errors.every(e => /due to access control checks/.test(e)), phone.errors.join('\n'))
    await phone.context.close()
  }
  console.log(JSON.stringify({ engine, passed: true }))
} finally {
  await browser.close()
}
