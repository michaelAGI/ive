// Built-UI checks for terminal search and the small colors used around it.
import assert from 'node:assert/strict'
import { mkdir } from 'node:fs/promises'
import { join } from 'node:path'
import { chromium, webkit } from 'playwright'
import { createTourFixture } from './interactive-onboarding-fixture.mjs'
import { terminalChrome, terminalSearchColors } from '../src/lib/terminalChrome.js'
import { profileColors } from '../src/lib/terminalProfiles.js'

const engine = process.env.IVE_QA_BROWSER || 'chromium'
const browser = await (engine === 'webkit' ? webkit : chromium).launch()
const out = process.env.IVE_SHOT_DIR
if (out) await mkdir(out, { recursive: true })
const rgb = hex => 'rgb(' + hex.slice(1).match(/../g).map(pair => parseInt(pair, 16)).join(', ') + ')'

try {
  const f = await createTourFixture(browser, {
    width: 1200, height: 860, settings: { product_tour_version: '2' },
    diff: ['diff --git a/theme.js b/theme.js', '--- a/theme.js', '+++ b/theme.js', '@@ -1 +1 @@',
      '-const color = "previous";', '+const color = "current";', ''].join('\n'),
    workspaces: [{ id: 'w', name: 'Website', path: '/isolated/website' }],
    sessions: [{ id: 's', workspace_id: 'w', name: 'Session', cli_type: 'claude',
      model: 'sonnet', status: 'idle', pty_alive: true, session_type: 'worker', tags: [] }],
    storage: { 'ive.experience-mode.v1': { mode: 'dev' },
      'ive.terminal-colors.v1': { name: 'Novel', custom: null },
      'ive.operator-desk': { activeWorkspaceId: 'w', activeSessionId: 's', openTabs: ['s'], showHome: false } },
    // The DOM renderer exposes the actual foreground and background of each cell.
    initScript: () => {
      const getContext = HTMLCanvasElement.prototype.getContext
      HTMLCanvasElement.prototype.getContext = function(type, ...args) {
        return type.includes('webgl') ? null : getContext.call(this, type, ...args)
      }
    },
  })
  const p = f.page
  await p.goto('http://ive-guide.test/#session-s')
  await p.locator('.ive-header').getByRole('button', { name: /^Terminal(?: \(.+\))?$/ }).click()
  await p.locator('[data-chat-composer] textarea:visible').first().fill('@global')
  const chip = p.locator('.ive-token-chip').filter({ hasText: '@global' }).first()
  await chip.waitFor()
  const screen = p.locator('[data-terminal-session="s"] .xterm-screen')
  await p.waitForFunction(() => document.querySelector('[data-terminal-session="s"] .xterm-rows')?.textContent.includes('IVE test transport'))
  f.controls.emit({ type: 'output', session_id: 's', data: '\r\nneedle one\r\nneedle two\r\n' })
  await screen.click({ button: 'right', position: { x: 45, y: 30 } })
  await p.getByRole('menuitem', { name: /Find in Terminal/i }).click()
  const input = p.getByRole('textbox', { name: 'Find in this terminal' })
  await input.fill('needle')
  const status = p.locator('[data-find-bar="terminal"] [data-find-status]')
  await p.waitForFunction(() => /2 of 2|2\/2/.test(document.querySelector('[data-find-bar="terminal"] [data-find-status]')?.textContent || ''))
  await input.press('Enter')
  const classes = {
    'text-purple-400': 'magenta', 'text-cyan-300': 'cyan', 'text-amber-300': 'warning',
    'text-orange-300': 'orange', 'text-zinc-500': 'faint', 'text-sky-200': 'accent',
    'text-red-400': 'danger', 'text-red-500': 'danger', 'text-red-600': 'danger',
    'text-violet-300': 'magenta', 'text-emerald-300': 'good',
  }
  for (const name of ['Novel', 'Ocean']) {
    if (name === 'Ocean') {
      await p.getByRole('button', { name: 'Settings', exact: true }).first().click()
      await p.locator('[data-settings-nav="general-settings"]').click()
      await p.getByLabel('Terminal colors', { exact: true }).selectOption(name)
      await p.getByRole('button', { name: 'Close settings' }).click()
      await p.setViewportSize({ width: 820, height: 740 })
    }
    const palette = profileColors({ name })
    const chrome = terminalChrome(palette)
    const search = terminalSearchColors(palette)
    const expected = [[search.active, search.activeInk], [search.match, search.matchInk]].map(pair => pair.map(rgb))
    await p.waitForFunction(expected => {
      const rows = [...document.querySelectorAll('[data-terminal-session="s"] .xterm-rows > div')]
        .filter(row => row.textContent.includes('needle'))
      return rows.length === 2 && rows.every((row, i) => {
        const cell = getComputedStyle(row.firstElementChild)
        return cell.backgroundColor === expected[i][0] && cell.color === expected[i][1]
      })
    }, expected)
    assert.equal(await input.inputValue(), 'needle')
    assert.match(await status.textContent(), /1 of 2|1\/2/)
    const rendered = await p.evaluate(classes => {
      return classes.map(cls => {
        const span = document.createElement('span')
        span.className = cls
        document.body.append(span)
        const color = getComputedStyle(span).color
        span.remove()
        return color
      })
    }, Object.keys(classes))
    assert.deepEqual(rendered, Object.values(classes).map(key => rgb(chrome[key])))
    await chip.waitFor()
    await p.waitForFunction(([fg, bg]) => {
      const chip = document.querySelector('.ive-token-chip')
      if (!chip) return false
      return getComputedStyle(chip).color === fg && getComputedStyle(chip).backgroundColor === bg &&
        getComputedStyle(chip.querySelector('.ive-token-chip-preview')).opacity === '1'
    }, [rgb(chrome.cyan), rgb(chrome.surface)])
    if (out) await p.screenshot({ path: join(out, engine + '-find-' + name + '.png') })
  }
  await input.press('Escape')
  await p.getByRole('button', { name: 'Review changes', exact: true }).first().click()
  const keyword = p.locator('[data-review-line-index] span.text-purple-400').filter({ hasText: 'const' }).first()
  await keyword.waitFor()
  const ocean = terminalChrome(profileColors({ name: 'Ocean' }))
  for (const [type, background] of [['remove', ocean['diff-del']], ['selected', ocean['diff-selected']]]) {
    if (type === 'selected') await keyword.click()
    await p.mouse.move(0, 0)
    await p.waitForFunction(([type, fg, bg]) => {
      const row = document.querySelector('[data-review-line-index] [data-diff-row-tone="' + type + '"]')
      const word = row?.querySelector('.text-purple-400')
      return word && getComputedStyle(row).backgroundColor === bg && getComputedStyle(word).color === fg
    }, [type, rgb(ocean.magenta), rgb(background)])
  }
  assert.deepEqual(f.errors, [])
  await f.context.close()
  console.log(engine + ': Novel and Ocean syntax, chips, errors and live terminal search passed')
} finally {
  await browser.close()
}
