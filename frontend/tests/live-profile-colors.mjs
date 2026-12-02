// Mermaid diagrams, the task whiteboard and the Picture-in-Picture controller
// follow theme and terminal-profile changes while they are open. Saved drawings
// and explicitly chosen pen colors keep their colors.
// Run: node tests/live-profile-colors.mjs   (IVE_QA_BROWSER=webkit for WebKit)
import assert from 'node:assert/strict'
import { createServer as freePort } from 'node:net'
import { fileURLToPath } from 'node:url'
import { mkdir } from 'node:fs/promises'
import { join } from 'node:path'
import { chromium, webkit } from 'playwright'
import { createServer } from 'vite'

const engine = process.env.IVE_QA_BROWSER || 'chromium'
const port = await new Promise((resolve) => {
  const probe = freePort().listen(0, '127.0.0.1', () => { const { port } = probe.address(); probe.close(() => resolve(port)) })
})
const server = await createServer({
  root: fileURLToPath(new URL('..', import.meta.url)),
  logLevel: 'error',
  ...(process.env.IVE_VITE_CACHE ? { cacheDir: process.env.IVE_VITE_CACHE } : {}),
  server: { host: '127.0.0.1', port, strictPort: true, hmr: false },
})
await server.listen()
const browser = await (engine === 'webkit' ? webkit : chromium).launch()

const SAVED_RECT = '#6366f1'
const CHOSEN_PEN = '#22c55e'
const APP_BOARD = '#0b0d14'
const APP_PEN = '#e4e4e7'

try {
  const page = await browser.newPage({ viewport: { width: 900, height: 900 } })
  const errors = []
  page.on('pageerror', (error) => errors.push(error.message))
  await page.goto(`http://127.0.0.1:${port}/tests/harness/live-profile-colors.html`)
  await page.waitForSelector('#mermaid svg')
  await page.waitForFunction(() => window.iveHarness)
  await page.evaluate(() => window.iveHarness.profile('Codex · Clear Dark'))
  await page.evaluate(() => window.iveHarness.openFloating())

  // Draw once with the default pen and once with an explicitly chosen color.
  const canvas = page.locator('#board canvas')
  const box = await canvas.boundingBox()
  const drag = async (y) => {
    await page.mouse.move(box.x + 100, box.y + y)
    await page.mouse.down()
    for (let x = 120; x <= 300; x += 20) await page.mouse.move(box.x + x, box.y + y)
    await page.mouse.up()
  }
  await page.locator('#board select').selectOption('8')
  await drag(150)
  await page.getByLabel(`Pen color ${CHOSEN_PEN}`).click()
  await drag(220)

  await page.waitForFunction(() => window.iveHarness.saved().elements.length === 4)
  const stored = await page.evaluate(() => JSON.parse(JSON.stringify(window.iveHarness.saved())))
  assert.equal(stored.elements[1].color, APP_PEN)
  assert.ok(stored.elements[2].color == null)
  assert.equal(stored.elements[3].color, CHOSEN_PEN)
  await page.evaluate(() => window.iveHarness.reopenBoard())

  // Buttons animate their background, Mermaid renders asynchronously. Read
  // again until everything has settled on the new palette.
  async function expectColors(label, expected = {}) {
    for (let attempt = 1; ; attempt++) {
      try {
        return await checkColors(label, expected)
      } catch (error) {
        if (attempt >= 40) throw error
        await new Promise((resolve) => setTimeout(resolve, 150))
      }
    }
  }

  async function checkColors(label, { board, pen } = {}) {
    const actual = await page.evaluate(() => {
      const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim()
      const probe = document.createElement('i')
      document.body.append(probe)
      const rgb = (value) => { probe.style.color = ''; probe.style.color = value; return getComputedStyle(probe).color }
      const hex = ([r, g, b]) => '#' + [r, g, b].map((c) => c.toString(16).padStart(2, '0')).join('')
      const canvas = document.querySelector('#board canvas')
      const dpr = window.devicePixelRatio || 1
      const pixel = (x, y) => hex(canvas.getContext('2d').getImageData(Math.round(x * dpr), Math.round(y * dpr), 1, 1).data)
      const frame = document.getElementById('floating').contentDocument
      const node = document.querySelector('#mermaid svg g.node rect, #mermaid svg g.node path, #mermaid svg g.node polygon')
      const result = {
        expected: {
          bg: rgb(css('--x-bg')), surface: rgb(css('--x-surface')), accent: rgb(css('--x-accent')),
          accentInk: rgb(css('--x-accent-ink')), ink: rgb(css('--x-ink')), tint: rgb(css('--x-tint')),
          bgHex: css('--x-bg').toLowerCase(), inkHex: css('--x-ink').toLowerCase(), scheme: document.documentElement.dataset.theme,
        },
        floating: {
          bg: getComputedStyle(frame.body).backgroundColor,
          shot: getComputedStyle(frame.getElementById('pip-shot')).color,
          shotBg: getComputedStyle(frame.getElementById('pip-shot')).backgroundColor,
          record: getComputedStyle(frame.getElementById('pip-rec')).color,
          scheme: getComputedStyle(frame.documentElement).colorScheme,
        },
        mermaid: { fill: getComputedStyle(node).fill, stroke: getComputedStyle(node).stroke },
        board: { bg: pixel(250, 270), defaultPen: pixel(210, 150), chosenPen: pixel(210, 220), saved: pixel(20, 40), gray: pixel(210, 90), grayEdge: pixel(210, 86) },
      }
      probe.remove()
      return result
    })
    const near = (a, b) => [1, 3, 5].every((i) => Math.abs(parseInt(a.slice(i, i + 2), 16) - parseInt(b.slice(i, i + 2), 16)) <= 2)
    const e = actual.expected
    assert.deepEqual(actual.floating, { bg: e.bg, shot: e.accentInk, shotBg: e.tint, record: e.ink, scheme: e.scheme }, `${label}: floating controls`)
    assert.deepEqual(actual.mermaid, { fill: e.surface, stroke: e.accent }, `${label}: Mermaid`)
    const boardBg = board || e.bgHex
    const penColor = pen || e.inkHex
    assert.ok(near(actual.board.bg, boardBg), `${label}: board surface ${actual.board.bg}, expected ${boardBg}`)
    assert.ok(near(actual.board.defaultPen, penColor), `${label}: default pen ${actual.board.defaultPen}, expected ${penColor}`)
    assert.ok(near(actual.board.chosenPen, CHOSEN_PEN), `${label}: chosen pen ${actual.board.chosenPen}`)
    assert.ok(near(actual.board.saved, SAVED_RECT), `${label}: saved drawing ${actual.board.saved}`)
    assert.ok(near(actual.board.gray, APP_PEN), label + ': fixed legacy gray')
    const outline = label.includes('Novel') ? penColor : boardBg
    assert.ok(near(actual.board.grayEdge, outline), label + ': gray outline ' + actual.board.grayEdge)
    assert.deepEqual(await page.evaluate(() => window.iveHarness.saved()), stored)
    console.log(`ok ${engine} ${label}: board ${actual.board.bg}, pen ${actual.board.defaultPen}, accent ${actual.mermaid.stroke}`)
  }

  await expectColors('Clear Dark')
  if (process.env.IVE_SHOT_DIR) {
    await mkdir(process.env.IVE_SHOT_DIR, { recursive: true })
    await page.screenshot({ path: join(process.env.IVE_SHOT_DIR, engine + '-board-clear-dark.png') })
  }
  await page.evaluate(() => window.iveHarness.profile('Pro'))
  await expectColors('Clear Dark → Pro (dark to dark)')
  await page.evaluate(() => window.iveHarness.profile('Novel'))
  await expectColors('Pro → Novel')
  if (process.env.IVE_SHOT_DIR) {
    await mkdir(process.env.IVE_SHOT_DIR, { recursive: true })
    await page.screenshot({ path: join(process.env.IVE_SHOT_DIR, engine + '-board-novel.png') })
  }
  await page.evaluate(() => { window.iveHarness.customFrom('Novel'); window.iveHarness.setColor('blue', '#b0306a') })
  await expectColors('Novel with own accent #b0306a')
  await page.evaluate(() => window.iveHarness.profile('app'))
  await expectColors('back to the app theme', { board: APP_BOARD, pen: APP_PEN })
  assert.deepEqual(errors, [])
} finally {
  await browser.close()
  await server.close()
}
