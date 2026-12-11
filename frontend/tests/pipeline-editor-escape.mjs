// Pipeline Editor (Cmd/Ctrl+Shift+L): Escape steps back ONE level at a time
// instead of closing the whole editor. Written test-first (feature/pipeline_improve);
// these checks FAIL on main and define the behaviour to build.
//
//   node tests/pipeline-editor-escape.mjs
//
// ── Selector contract the implementation must provide ────────────────────────
//   [data-pipeline-editor]                 root of the editor, in BOTH views
//   [data-pipeline-view="overview"]        presets (templates) + "Your Pipelines" list
//   [data-pipeline-view="canvas"]          graph canvas of one pipeline
//   [data-pipeline-name]                   pipeline name <input> in the canvas toolbar
//   [data-pipeline-back]                   the "Back to list" toolbar button
//   [data-pipeline-run]                    the Run / Save & Run toolbar button
//   [data-pipeline-stage="<id>"]           stage node; gets data-selected="true" while selected
//   [data-pipeline-port="out"]             output port inside a stage node (starts an edge)
//   [data-pipeline-var-dialog]             variable dialog shown by Run when manual {vars} exist
//   [data-pipeline-unsaved-dialog]         "save changes first?" prompt when leaving a dirty canvas
//     [data-unsaved-action="save"]           save, then continue (back to overview)
//     [data-unsaved-action="discard"]        drop changes, continue (back to overview)
//     [data-unsaved-action="cancel"]         stay in the canvas, changes kept
// Escape inside the unsaved dialog behaves like "cancel".
// Escape inside an input/textarea/select only blurs it (editor state unchanged).
// ─────────────────────────────────────────────────────────────────────────────
import { mkdtemp, rm, readFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { chromium, webkit } from 'playwright'
import { createServer } from 'vite'

const cliFeatures = JSON.parse(await readFile(new URL('./fixtures/cli-profiles.json', import.meta.url), 'utf8'))

const testDir = await mkdtemp(join(tmpdir(), 'ive-pipeline-esc-vite-'))
const server = await createServer({
  root: fileURLToPath(new URL('..', import.meta.url)),
  cacheDir: join(testDir, 'node_modules', '.vite'),
  server: { host: '127.0.0.1', port: Number(process.env.IVE_TEST_PORT || 5307), strictPort: true, open: false },
  logLevel: 'error',
})
await server.listen()
const url = server.resolvedUrls.local[0]
// The app's window is WebKit: the release QA runs this in both engines.
const engine = process.env.IVE_QA_BROWSER === 'webkit' ? webkit : chromium
const browser = await engine.launch()

const failures = []
let total = 0
const check = (name, ok, detail = '') => {
  total++
  console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? ` (${detail})` : ''}`)
  if (!ok) failures.push(name)
}

// A Playwright timeout inside one scenario is recorded as a FAIL for that scenario
// (not a crash), so one red scenario can never hide the ones after it.
const section = async (name, fn) => {
  try { await fn() } catch (e) { check(`${name}: scenario aborted`, false, String(e.message).split('\n')[0]) }
}

const ws = { id: 'ws', name: 'Demo app', path: '/isolated/demo-app', color: '#1647ff' }
const stage = (id, name, x, extra = {}) => ({
  id, name, type: 'agent', session_type: 'worker', position: { x, y: 80 }, config: {}, prompt_template: 'Do the work', ...extra,
})
const makePipelines = () => [
  { id: 'preset1', name: 'Plan and Build', description: 'A preset', preset: true, workspace_id: null, status: 'active',
    stages: [stage('p-a', 'Plan', 40), stage('p-b', 'Build', 320)],
    transitions: [{ id: 'p-t', source: 'p-a', target: 'p-b', condition: 'always', condition_config: {}, label: '' }], triggers: [] },
  { id: 'pipe1', name: 'My Pipeline', description: '', preset: false, workspace_id: 'ws', status: 'draft',
    stages: [stage('a', 'Alpha', 40), stage('b', 'Beta', 320)],
    transitions: [{ id: 't1', source: 'a', target: 'b', condition: 'always', condition_config: {}, label: '' }], triggers: [] },
  { id: 'pipe2', name: 'Needs Input', description: '', preset: false, workspace_id: 'ws', status: 'draft',
    stages: [stage('v', 'Ask', 40, { prompt_template: 'Research {goal}' })], transitions: [], triggers: [] },
]

async function setup() {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' })
  await context.addInitScript(() => {
    localStorage.setItem('cc-pwa-install-dismissed-v1', '1')
    localStorage.setItem('ive_client_name', 'Pipeline QA')
    localStorage.setItem('cc-soundEnabled', '0')
    localStorage.setItem('ive-theme.v2', 'light')
    localStorage.setItem('cc-terminalBoardMode', '0')
  })
  await context.routeWebSocket('**/ws', (socket) => socket.onMessage(() => {}))
  const calls = { put: [], post: [], runs: [] }
  const pipelines = makePipelines()
  await context.route('**/api/**', async (route) => {
    const req = route.request(), p = new URL(req.url()).pathname.slice(4), method = req.method()
    let value = []
    if (p === '/extensions') value = { edition: 'integrated-dev', extensions: [{ id: 'sandbox' }] }
    else if (p === '/whoami') value = { actor_kind: 'localhost', mode: 'full', label: 'QA' }
    else if (p.startsWith('/settings/')) value = { value: p.endsWith('/product_tour_version') ? '2' : 'qa' }
    else if (p === '/settings') value = {}
    else if (p === '/workspaces') value = [ws]
    else if (p === '/sessions' && method === 'GET') value = []
    else if (p === '/cli-info/features') value = cliFeatures
    else if (p === '/cli-info') value = { available_clis: { claude: true }, version: 'QA' }
    else if (p === '/runtime/status') value = { multiplayer: { enabled: false }, tunnel: { running: false } }
    else if (p === '/cost') value = []
    else if (p === '/pipelines' && method === 'GET') value = pipelines
    else if (p === '/pipelines' && method === 'POST') {
      const body = req.postDataJSON(); calls.post.push(body)
      value = { ...body, id: `new${calls.post.length}`, preset: false }
      pipelines.push(value)
    } else if (/^\/pipelines\/[^/]+$/.test(p) && method === 'PUT') {
      const body = req.postDataJSON(); calls.put.push({ id: p.split('/')[2], body })
      const existing = pipelines.find((x) => x.id === p.split('/')[2]) || {}
      value = { ...existing, ...body, id: p.split('/')[2] }
    } else if (p === '/pipeline-runs' && method === 'POST') { calls.runs.push(req.postDataJSON()); value = { id: 'run1' } }
    else if (p === '/pipeline-runs') value = []
    else if (method !== 'GET') value = {}
    await route.fulfill({ json: value })
  })
  const page = await context.newPage()
  page.setDefaultTimeout(8000)
  const errors = []
  page.on('pageerror', (e) => errors.push(e.message))
  await page.goto(url)
  await page.waitForFunction(() => document.querySelector('#root')?.children.length > 0)
  await page.locator('#ive-project-sidebar').waitFor()
  await page.waitForTimeout(500)
  return { context, page, errors, calls }
}

const editor = (page) => page.locator('[data-pipeline-editor]')
const view = async (page) => page.evaluate(() => document.querySelector('[data-pipeline-view]')?.dataset.pipelineView ?? null)
const esc = async (page) => { await page.keyboard.press('Escape'); await page.waitForTimeout(250) }
const openEditor = async (page) => {
  await page.keyboard.press('ControlOrMeta+Shift+L')
  await editor(page).waitFor()
}
const openCanvas = async (page, title = 'My Pipeline') => {
  await openEditor(page)
  await page.locator('[data-pipeline-view="overview"]').getByText(title, { exact: true }).click()
  await page.locator('[data-pipeline-view="canvas"]').waitFor()
}
const selectStage = async (page, id) => {
  await page.locator(`[data-pipeline-stage="${id}"]`).click()
  await page.waitForTimeout(150)
}
const makeDirty = async (page) => {
  await page.locator('[data-pipeline-name]').fill('Renamed pipeline')
  await page.locator('[data-pipeline-name]').blur()
}

try {
  // ── 1. Overview: Esc closes the editor (top level) ──
  await section('Overview: Esc closes the editor (top level)', async () => {
    const { context, page, errors } = await setup()
    await openEditor(page)
    check('Ctrl/Cmd+Shift+L opens the editor on the overview', (await view(page)) === 'overview')
    check('overview lists presets (templates) and own pipelines', await page.locator('[data-pipeline-view="overview"]').getByText('Plan and Build').count() >= 1
      && await page.locator('[data-pipeline-view="overview"]').getByText('My Pipeline', { exact: true }).count() >= 1)
    await esc(page)
    check('Esc on the overview closes the editor', await editor(page).count() === 0)
    check('overview Esc: no page errors', errors.length === 0, errors.join(' | '))
    await context.close()
  })

  // ── 2. Canvas, nothing selected: Esc goes BACK to the overview, editor stays open ──
  await section('Canvas, nothing selected: Esc goes BACK to the overview, editor stays open', async () => {
    const { context, page, calls } = await setup()
    await openCanvas(page)
    await esc(page)
    check('Esc on the canvas does NOT close the editor', await editor(page).count() === 1)
    check('Esc on the canvas returns to the overview', (await view(page)) === 'overview', String(await view(page)))
    check('overview after Esc shows the pipeline list again', await page.locator('[data-pipeline-view="overview"]').getByText('My Pipeline', { exact: true }).count() >= 1)
    check('clean back-navigation does not save', calls.put.length === 0)
    await esc(page)
    check('second Esc (now on overview) closes the editor', await editor(page).count() === 0)
    await context.close()
  })

  // ── 3. Stage selected: first Esc only deselects ──
  await section('Stage selected: first Esc only deselects', async () => {
    const { context, page } = await setup()
    await openCanvas(page)
    await selectStage(page, 'a')
    check('clicking a stage selects it', await page.locator('[data-pipeline-stage="a"][data-selected="true"]').count() === 1)
    await esc(page)
    check('Esc with a selection keeps the editor open', await editor(page).count() === 1)
    check('Esc with a selection stays on the canvas', (await view(page)) === 'canvas', String(await view(page)))
    check('Esc deselects the stage', await page.locator('[data-pipeline-stage][data-selected="true"]').count() === 0)
    await esc(page)
    check('next Esc goes back to the overview', (await view(page)) === 'overview', String(await view(page)))
    await context.close()
  })

  // ── 4. Edge-drawing mode: first Esc only cancels the edge ──
  await section('Edge-drawing mode: first Esc only cancels the edge', async () => {
    const { context, page } = await setup()
    await openCanvas(page)
    await page.locator('[data-pipeline-stage="a"] [data-pipeline-port="out"]').dispatchEvent('mousedown')
    await page.waitForTimeout(150)
    check('edge mode shows its hint', await page.getByText('Esc to cancel').count() === 1)
    await esc(page)
    check('Esc cancels edge mode', await page.getByText('Esc to cancel').count() === 0)
    check('Esc in edge mode keeps editor + canvas', await editor(page).count() === 1 && (await view(page)) === 'canvas')
    await context.close()
  })

  // ── 5. Focus in an input: Esc only blurs ──
  await section('Focus in an input: Esc only blurs', async () => {
    const { context, page } = await setup()
    await openCanvas(page)
    await page.locator('[data-pipeline-name]').focus()
    await esc(page)
    check('Esc in the name input keeps editor + canvas', await editor(page).count() === 1 && (await view(page)) === 'canvas')
    check('Esc in the name input blurs it', await page.evaluate(() => document.activeElement?.hasAttribute('data-pipeline-name')) === false)
    await context.close()
  })

  // ── 6. Variable dialog: Esc closes only the dialog ──
  await section('Variable dialog: Esc closes only the dialog', async () => {
    const { context, page, calls } = await setup()
    await openCanvas(page, 'Needs Input')
    await page.locator('[data-pipeline-run]').click()
    await page.locator('[data-pipeline-var-dialog]').waitFor()
    await esc(page)
    check('Esc closes the variable dialog', await page.locator('[data-pipeline-var-dialog]').count() === 0)
    check('Esc on the dialog keeps editor + canvas', await editor(page).count() === 1 && (await view(page)) === 'canvas')
    check('closing the dialog does not start a run', calls.runs.length === 0)
    await context.close()
  })

  // ── 7. Dirty canvas: Esc asks before leaving ──
  await section('Dirty canvas: Esc asks before leaving', async () => {
    const { context, page, calls } = await setup()
    await openCanvas(page)
    await makeDirty(page)
    await esc(page)
    check('dirty: Esc shows the unsaved-changes prompt', await page.locator('[data-pipeline-unsaved-dialog]').count() === 1)
    check('dirty: prompt offers save / discard / cancel', await page.evaluate(() =>
      ['save', 'discard', 'cancel'].every((a) => document.querySelector(`[data-pipeline-unsaved-dialog] [data-unsaved-action="${a}"]`))))
    check('dirty: still on canvas while prompt is open', (await view(page)) === 'canvas')
    check('dirty: nothing saved before the user decides', calls.put.length === 0)

    await esc(page)
    check('Esc inside the prompt cancels it (editor + canvas stay)', await page.locator('[data-pipeline-unsaved-dialog]').count() === 0
      && await editor(page).count() === 1 && (await view(page)) === 'canvas')
    check('cancel keeps the unsaved edit', (await page.locator('[data-pipeline-name]').inputValue()) === 'Renamed pipeline')
    check('cancel does not save', calls.put.length === 0)

    await esc(page)
    await page.locator('[data-unsaved-action="cancel"]').click()
    check('"cancel" button keeps the canvas open', (await view(page)) === 'canvas' && calls.put.length === 0)

    await esc(page)
    await page.locator('[data-unsaved-action="save"]').click()
    await page.waitForTimeout(400)
    check('"save" PUTs the changed pipeline', calls.put.length === 1 && calls.put[0].id === 'pipe1' && calls.put[0].body.name === 'Renamed pipeline', JSON.stringify(calls.put[0]?.body?.name))
    check('"save" then returns to the overview (editor stays open)', (await view(page)) === 'overview' && await editor(page).count() === 1)
    await context.close()
  })

  // ── 8. Dirty + discard ──
  await section('Dirty + discard', async () => {
    const { context, page, calls } = await setup()
    await openCanvas(page)
    await makeDirty(page)
    await esc(page)
    await page.locator('[data-unsaved-action="discard"]').click()
    await page.waitForTimeout(300)
    check('"discard" returns to the overview without saving', (await view(page)) === 'overview' && calls.put.length === 0)
    check('"discard" really dropped the edit (original name listed)', await page.locator('[data-pipeline-view="overview"]').getByText('My Pipeline', { exact: true }).count() >= 1
      && await page.locator('[data-pipeline-view="overview"]').getByText('Renamed pipeline').count() === 0)
    // reopening the pipeline starts clean
    await page.locator('[data-pipeline-view="overview"]').getByText('My Pipeline', { exact: true }).click()
    await page.locator('[data-pipeline-view="canvas"]').waitFor()
    check('reopened pipeline is clean (no leftover edit, no prompt on Esc)', (await page.locator('[data-pipeline-name]').inputValue()) === 'My Pipeline')
    await esc(page)
    check('clean Esc after discard goes straight back', (await view(page)) === 'overview' && await page.locator('[data-pipeline-unsaved-dialog]').count() === 0)
    await context.close()
  })

  // ── 9. The toolbar back button shares the same guard ──
  await section('The toolbar back button shares the same guard', async () => {
    const { context, page, calls } = await setup()
    await openCanvas(page)
    await page.locator('[data-pipeline-back]').click()
    await page.waitForTimeout(250)
    check('back button (clean) returns to the overview', (await view(page)) === 'overview')
    await page.locator('[data-pipeline-view="overview"]').getByText('My Pipeline', { exact: true }).click()
    await page.locator('[data-pipeline-view="canvas"]').waitFor()
    await makeDirty(page)
    await page.locator('[data-pipeline-back]').click()
    await page.waitForTimeout(250)
    check('back button (dirty) shows the same unsaved prompt', await page.locator('[data-pipeline-unsaved-dialog]').count() === 1 && calls.put.length === 0)
    await context.close()
  })

  // ── 10. Template (preset) tile → canvas → Esc → overview ──
  await section('Template (preset) tile → canvas → Esc → overview', async () => {
    const { context, page } = await setup()
    await openEditor(page)
    await page.locator('[data-pipeline-view="overview"]').getByText('Plan and Build').first().click()
    await page.locator('[data-pipeline-view="canvas"]').waitFor()
    await esc(page)
    check('Esc after opening a template returns to the overview', (await view(page)) === 'overview' && await editor(page).count() === 1)
    await context.close()
  })

  // ── 11. Esc must not leak to the app (no Session/Board level change, no double handling) ──
  await section('Esc must not leak to the app (no Session/Board level change, no double handling)', async () => {
    const { context, page } = await setup()
    const before = await page.evaluate(() => location.hash)
    await openCanvas(page)
    await esc(page)
    await esc(page)
    check('editor fully closed after two Escs from the canvas', await editor(page).count() === 0)
    check('Esc chain leaves the app level (URL hash) untouched', (await page.evaluate(() => location.hash)) === before)
    await openEditor(page)
    check('editor reopens on the overview after a full close', (await view(page)) === 'overview')
    await context.close()
  })
} finally {
  await browser.close()
  await server.close()
  await rm(testDir, { recursive: true, force: true })
}
console.log(`\n${total - failures.length}/${total} checks passed`)
if (failures.length) process.exitCode = 1
