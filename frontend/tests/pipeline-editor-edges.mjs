// Pipeline Editor graph edges: big hit area + draggable (re-routable) edges that
// persist. Written test-first (feature/pipeline_improve); these checks FAIL on the
// current code and define the behaviour to build.
//
//   node tests/pipeline-editor-edges.mjs        (IVE_TEST_PORT overrides 5308)
//
// ── Selector / data contract the implementation must provide ─────────────────
//   (shared with pipeline-editor-escape.mjs)
//   [data-pipeline-editor] [data-pipeline-view="overview|canvas"] [data-pipeline-back]
//   [data-pipeline-stage="<id>"]            stage node
//   [data-pipeline-name]                    pipeline name input
//
//   NEW for edges:
//   [data-pipeline-edge="<transition id>"]  the <g> of one edge; data-selected="true" while selected
//   [data-pipeline-edge-hit]                invisible <path> INSIDE that <g>, same geometry as the
//                                           visible line, stroke-width >= 16 (user units), transparent
//                                           stroke, pointer-events that make the stroke clickable.
//                                           A click on it (also 7px beside the line) selects the edge.
//   [data-pipeline-edge-handle]             drag handle INSIDE the selected edge's <g>; rendered only
//                                           while the edge is selected; its centre sits ON the path.
//                                           Dragging it re-routes the edge, so the path passes through
//                                           the handle's new position.
//   Geometry persisted on the transition as  `control: { x, y }`  — an absolute point in canvas
//   coordinates (same space as stage.position, independent of zoom/pan). Absent/null = automatic
//   route (today's bezier). Saved unchanged inside `transitions[]` of PUT /pipelines/:id; the
//   other transition fields (id/source/target/condition/condition_config/label) stay intact.
//   The backend stores `transitions` as an opaque JSON blob, so no backend change is required.
//
//   Double-click on the handle resets the edge to the automatic route: `control` becomes null (or is
//   removed), the path equals the automatic path again, the pipeline is dirty, and saving sends the
//   transition without a control point.
//   Backward edges (target left of source): the route leaves the source port to the RIGHT, arrives at the
//   target port from the LEFT, never reverses x direction close to a port (no hooks) and never crosses
//   itself — with the automatic route AND with any control point.
//
//   Behaviour: dragging the handle marks the pipeline dirty ("unsaved"), does NOT pan the canvas,
//   does NOT move any stage and keeps the edge selected. Delete/Backspace still deletes the
//   selected edge. Moving a connected stage keeps the edge attached to it (and the handle on the line).
// ─────────────────────────────────────────────────────────────────────────────
import { mkdtemp, rm, readFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { chromium, webkit } from 'playwright'
import { createServer } from 'vite'

const cliFeatures = JSON.parse(await readFile(new URL('./fixtures/cli-profiles.json', import.meta.url), 'utf8'))

const testDir = await mkdtemp(join(tmpdir(), 'ive-pipeline-edges-vite-'))
const server = await createServer({
  root: fileURLToPath(new URL('..', import.meta.url)),
  cacheDir: join(testDir, 'node_modules', '.vite'),
  server: { host: '127.0.0.1', port: Number(process.env.IVE_TEST_PORT || 5308), strictPort: true, open: false },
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
// A Playwright timeout inside one scenario is a FAIL for that scenario, never a crash.
const section = async (name, fn) => {
  try { await fn() } catch (e) { check(`${name}: scenario aborted`, false, String(e.message).split('\n')[0]) }
}

const ws = { id: 'ws', name: 'Demo app', path: '/isolated/demo-app', color: '#1647ff' }
const stage = (id, name, x, y, extra = {}) => ({
  id, name, type: 'agent', session_type: 'worker', position: { x, y }, config: {}, prompt_template: 'Do the work', ...extra,
})
// a (40,80) -> b (420,240): a diagonal edge with a clearly non-degenerate bezier.
// pipe2 already carries a saved `control` point (loaded geometry).
const makePipelines = () => [
  { id: 'pipe1', name: 'My Pipeline', description: '', preset: false, workspace_id: 'ws', status: 'draft',
    stages: [stage('a', 'Alpha', 40, 80), stage('b', 'Beta', 420, 240)],
    transitions: [{ id: 't1', source: 'a', target: 'b', condition: 'always', condition_config: {}, label: '' }], triggers: [] },
  { id: 'pipe2', name: 'Routed Pipeline', description: '', preset: false, workspace_id: 'ws', status: 'draft',
    stages: [stage('a', 'Alpha', 40, 80), stage('b', 'Beta', 420, 240)],
    transitions: [{ id: 't1', source: 'a', target: 'b', condition: 'always', condition_config: {}, label: '', control: { x: 330, y: 420 } }], triggers: [] },
  // backward edge g (right) -> a (left): auto route / far control point
  { id: 'pipe3', name: 'Backward Pipeline', description: '', preset: false, workspace_id: 'ws', status: 'draft',
    stages: [stage('a', 'Alpha', 40, 240), stage('g', 'Gamma', 600, 80)],
    transitions: [{ id: 't1', source: 'g', target: 'a', condition: 'always', condition_config: {}, label: '' }], triggers: [] },
  { id: 'pipe4', name: 'Backward Routed', description: '', preset: false, workspace_id: 'ws', status: 'draft',
    stages: [stage('a', 'Alpha', 40, 240), stage('g', 'Gamma', 600, 80)],
    transitions: [{ id: 't1', source: 'g', target: 'a', condition: 'always', condition_config: {}, label: '', control: { x: 340, y: 560 } }], triggers: [] },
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
  const calls = { put: [] }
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
    else if (/^\/pipelines\/[^/]+$/.test(p) && method === 'PUT') {
      const id = p.split('/')[2], body = req.postDataJSON(); calls.put.push({ id, body })
      const i = pipelines.findIndex((x) => x.id === id)
      value = { ...(pipelines[i] || {}), ...body, id }
      if (i >= 0) pipelines[i] = value // a "server" that really persists, so reopen sees saved geometry
    } else if (p === '/pipeline-runs') value = []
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

const openCanvas = async (page, title = 'My Pipeline') => {
  await page.keyboard.press('ControlOrMeta+Shift+L')
  await page.locator('[data-pipeline-editor]').waitFor()
  await page.locator('[data-pipeline-view="overview"]').getByText(title, { exact: true }).click()
  await page.locator('[data-pipeline-view="canvas"]').waitFor()
  await page.waitForTimeout(150)
}
const back = async (page) => { await page.locator('[data-pipeline-back]').click(); await page.waitForTimeout(250) }
const edge = (page, id = 't1') => page.locator(`[data-pipeline-edge="${id}"]`)
const isDirty = async (page) => (await page.getByText('unsaved', { exact: true }).count()) > 0
const save = async (page) => { await page.getByRole('button', { name: 'Save', exact: true }).click(); await page.waitForTimeout(400) }
const box = async (page, id) => page.locator(`[data-pipeline-stage="${id}"]`).boundingBox()
const dAttr = async (page, id = 't1') => edge(page, id).locator('[data-pipeline-edge-hit]').getAttribute('d')
const select = async (page, id = 't1') => {
  const m = await edgeGeom(page, id)
  await page.mouse.click(m.mid.x, m.mid.y)
  await page.waitForTimeout(150)
}

// Screen-space geometry of an edge, measured on its hit path: midpoint, unit normal,
// screen stroke width, and a helper to measure the distance from a point to the path.
async function edgeGeom(page, id = 't1') {
  return edge(page, id).locator('[data-pipeline-edge-hit]').evaluate((el) => {
    const len = el.getTotalLength(), m = el.getScreenCTM()
    const toScreen = (pt) => ({ x: m.a * pt.x + m.c * pt.y + m.e, y: m.b * pt.x + m.d * pt.y + m.f })
    const mid = toScreen(el.getPointAtLength(len / 2))
    const a = toScreen(el.getPointAtLength(len / 2 - 1)), b = toScreen(el.getPointAtLength(len / 2 + 1))
    const tx = b.x - a.x, ty = b.y - a.y, tl = Math.hypot(tx, ty) || 1
    const sw = parseFloat(getComputedStyle(el).strokeWidth) || 0
    return { mid, normal: { x: -ty / tl, y: tx / tl }, strokeScreen: sw * Math.hypot(m.a, m.b), len }
  })
}
const handleCenter = async (page, id = 't1') => {
  const b = await edge(page, id).locator('[data-pipeline-edge-handle]').boundingBox()
  return b && { x: b.x + b.width / 2, y: b.y + b.height / 2 }
}
// Distance (screen px) from a screen point to the edge path.
const distToPath = async (page, pt, id = 't1') => edge(page, id).locator('[data-pipeline-edge-hit]').evaluate((el, p) => {
  const len = el.getTotalLength(), m = el.getScreenCTM()
  let best = Infinity
  for (let i = 0; i <= 400; i++) {
    const q = el.getPointAtLength((len * i) / 400)
    best = Math.min(best, Math.hypot(m.a * q.x + m.c * q.y + m.e - p.x, m.b * q.x + m.d * q.y + m.f - p.y))
  }
  return best
}, pt)
// Path samples in canvas (user) units + shape verdicts for backward-edge routing.
const shape = async (page, id = 't1') => edge(page, id).locator('[data-pipeline-edge-hit]').evaluate((el) => {
  const len = el.getTotalLength(), N = 400
  const pts = []
  for (let i = 0; i <= N; i++) { const q = el.getPointAtLength((len * i) / N); pts.push([q.x, q.y]) }
  const at = (l) => { const q = el.getPointAtLength(Math.max(0, Math.min(len, l))); return [q.x, q.y] }
  const ccw = (a, b, c) => (c[1] - a[1]) * (b[0] - a[0]) - (b[1] - a[1]) * (c[0] - a[0])
  const cross = (p1, p2, p3, p4) => ccw(p1, p3, p4) * ccw(p2, p3, p4) < 0 && ccw(p1, p2, p3) * ccw(p1, p2, p4) < 0
  let crossings = 0
  for (let i = 0; i < N; i++) for (let j = i + 3; j < N; j++) if (cross(pts[i], pts[i + 1], pts[j], pts[j + 1])) crossings++
  const monotoneX = (from, to) => { let ok = true; for (let l = from; l < to; l += 2) if (at(l + 2)[0] < at(l)[0] - 0.01) ok = false; return ok }
  return {
    crossings,
    leavesRight: at(10)[0] > at(0)[0] + 3,
    arrivesFromLeft: at(len)[0] > at(len - 10)[0] + 3,
    noHookAtStart: monotoneX(0, 30),
    noHookAtEnd: monotoneX(len - 32, len - 2),
    start: at(0), end: at(len),
  }
})
const drag = async (page, from, dx, dy) => {
  await page.mouse.move(from.x, from.y)
  await page.mouse.down()
  await page.mouse.move(from.x + dx / 2, from.y + dy / 2, { steps: 4 })
  await page.mouse.move(from.x + dx, from.y + dy, { steps: 6 })
  await page.mouse.up()
  await page.waitForTimeout(200)
}
const near = (a, b, tol) => Math.abs(a - b) <= tol

try {
  // ── 1. Hit area: invisible, wide path next to the visible line ──
  await section('Hit area: wide invisible path', async () => {
    const { context, page, errors } = await setup()
    await openCanvas(page)
    check('edge group is exposed as [data-pipeline-edge]', await edge(page).count() === 1)
    const hit = edge(page).locator('[data-pipeline-edge-hit]')
    check('edge has a [data-pipeline-edge-hit] path', await hit.count() === 1)
    if (await hit.count() === 1) {
      const g = await edgeGeom(page)
      check('hit path is >= 16px wide on screen', g.strokeScreen >= 16, `${g.strokeScreen.toFixed(1)}px`)
      const s = await hit.evaluate((el) => { const c = getComputedStyle(el); return { stroke: c.stroke, op: c.strokeOpacity, pe: c.pointerEvents, fill: c.fill } })
      check('hit path is invisible (transparent stroke or opacity 0)', /rgba\(0, 0, 0, 0\)|transparent/.test(s.stroke) || s.op === '0' || await hit.getAttribute('opacity') === '0', JSON.stringify(s))
      check('hit path takes pointer events on its stroke', /stroke|all|visible/.test(s.pe) && s.pe !== 'visiblefill', s.pe)
      check('hit path has the same geometry as the visible line', await hit.getAttribute('d') === await edge(page).locator('path:not([data-pipeline-edge-hit])').first().getAttribute('d'))
    }
    check('hit area: no page errors', errors.length === 0, errors.join(' | '))
    await context.close()
  })

  // ── 2. Click beside the line (inside the hit area) selects; far away does not ──
  await section('Selection via the enlarged hit area', async () => {
    const { context, page } = await setup()
    await openCanvas(page)
    const g = await edgeGeom(page)
    check('edge not selected initially', await edge(page).getAttribute('data-selected') !== 'true')
    await page.mouse.click(g.mid.x + g.normal.x * 7, g.mid.y + g.normal.y * 7)
    await page.waitForTimeout(150)
    check('click 7px beside the line selects the edge', await edge(page).getAttribute('data-selected') === 'true')
    check('selecting an edge opens the Transition properties', await page.getByText('Transition', { exact: true }).count() >= 1)
    check('no handle until selected → handle visible now', await edge(page).locator('[data-pipeline-edge-handle]').count() === 1)
    await page.mouse.click(g.mid.x + g.normal.x * 40, g.mid.y + g.normal.y * 40)
    await page.waitForTimeout(150)
    check('click 40px beside the line deselects (outside the hit area)', await edge(page).getAttribute('data-selected') !== 'true')
    check('handle disappears when deselected', await edge(page).locator('[data-pipeline-edge-handle]').count() === 0)
    await page.mouse.click(g.mid.x - g.normal.x * 7, g.mid.y - g.normal.y * 7)
    await page.waitForTimeout(150)
    check('hit area is symmetric: 7px on the other side selects too', await edge(page).getAttribute('data-selected') === 'true')
    await context.close()
  })

  // ── 3. Drag the handle: re-routes, dirty, no pan, no node movement ──
  await section('Drag handle re-routes the edge', async () => {
    const { context, page, errors } = await setup()
    await openCanvas(page)
    const d0 = await dAttr(page)
    const a0 = await box(page, 'a'), b0 = await box(page, 'b')
    await select(page)
    check('clean before dragging', !(await isDirty(page)))
    const h0 = await handleCenter(page)
    check('handle sits on the edge path', h0 !== null && (await distToPath(page, h0)) <= 3, h0 ? `${(await distToPath(page, h0)).toFixed(1)}px` : 'no handle')
    if (h0) {
      await drag(page, h0, 60, 90)
      const h1 = await handleCenter(page)
      check('handle followed the pointer', h1 !== null && near(h1.x, h0.x + 60, 3) && near(h1.y, h0.y + 90, 3), JSON.stringify(h1))
      check('edge path changed', (await dAttr(page)) !== d0)
      check('edge now passes through the handle', h1 !== null && (await distToPath(page, h1)) <= 3)
      check('dragging the edge marks the pipeline dirty ("unsaved")', await isDirty(page))
      check('edge stays selected after the drag', await edge(page).getAttribute('data-selected') === 'true')
      const a1 = await box(page, 'a'), b1 = await box(page, 'b')
      check('no stage moved while dragging the edge', near(a1.x, a0.x, 0.5) && near(a1.y, a0.y, 0.5) && near(b1.x, b0.x, 0.5) && near(b1.y, b0.y, 0.5))
      check('canvas did not pan (stages stayed put)', near(a1.x - a0.x, 0, 0.5) && near(b1.y - b0.y, 0, 0.5))
    }
    check('edge drag: no page errors', errors.length === 0, errors.join(' | '))
    await context.close()
  })

  // ── 4. A click on the handle without moving is not a change ──
  await section('Click on the handle without moving stays clean', async () => {
    const { context, page } = await setup()
    await openCanvas(page)
    await select(page)
    const h = await handleCenter(page)
    if (h) { await page.mouse.click(h.x, h.y); await page.waitForTimeout(150) }
    check('handle click without movement does not dirty the pipeline', h !== null && !(await isDirty(page)))
    check('handle click keeps the edge selected', await edge(page).getAttribute('data-selected') === 'true')
    await context.close()
  })

  // ── 5. Save sends the geometry; reopen shows it again ──
  await section('Save persists the geometry; reopen restores it', async () => {
    const { context, page, calls } = await setup()
    await openCanvas(page)
    const a0 = await box(page, 'a')
    await select(page)
    const h0 = await handleCenter(page)
    if (h0) await drag(page, h0, 60, 90)
    const dRouted = await dAttr(page)
    await save(page)
    check('Save issues exactly one PUT for the pipeline', calls.put.length === 1 && calls.put[0].id === 'pipe1', String(calls.put.length))
    const t = calls.put[0]?.body?.transitions?.[0]
    const c = t?.control
    check('PUT transition carries numeric control {x, y}', !!c && Number.isFinite(c.x) && Number.isFinite(c.y), JSON.stringify(c))
    // canvas coords: screen px - stage a screen origin + stage a position (40,80); zoom is 1 here
    const exp = h0 && { x: h0.x + 60 - (a0.x - 40), y: h0.y + 90 - (a0.y - 80) }
    check('control equals the dropped handle position in canvas coordinates (±2)', !!c && !!exp && near(c.x, exp.x, 2) && near(c.y, exp.y, 2), `${JSON.stringify(c)} vs ${JSON.stringify(exp)}`)
    check('other transition fields stay intact', !!t && t.id === 't1' && t.source === 'a' && t.target === 'b' && t.condition === 'always' && t.label === '' && typeof t.condition_config === 'object')
    check('stage positions are unchanged in the PUT', calls.put[0]?.body?.stages?.[0]?.position?.x === 40 && calls.put[0]?.body?.stages?.[1]?.position?.y === 240)
    check('after saving the pipeline is clean', !(await isDirty(page)))

    await back(page)
    await page.locator('[data-pipeline-view="overview"]').getByText('My Pipeline', { exact: true }).click()
    await page.locator('[data-pipeline-view="canvas"]').waitFor()
    await page.waitForTimeout(150)
    check('reopened pipeline draws the saved route', (await dAttr(page)) === dRouted)
    await select(page)
    const h2 = await handleCenter(page)
    check('reopened: handle is where it was dropped', h2 !== null && !!exp && near(h2.x, exp.x + ((await box(page, 'a')).x - 40), 2) && near(h2.y, exp.y + ((await box(page, 'a')).y - 80), 2))
    await context.close()
  })

  // ── 6. Pre-saved geometry is honoured on load ──
  await section('Pre-saved control point is honoured on load', async () => {
    const { context, page } = await setup()
    await openCanvas(page, 'Routed Pipeline')
    const a = await box(page, 'a')
    const ctl = { x: a.x - 40 + 330, y: a.y - 80 + 420 }
    check('loaded edge passes through its saved control point', (await edge(page).count()) === 1 && (await distToPath(page, ctl)) <= 3,
      `${(await edge(page).count()) ? (await distToPath(page, ctl)).toFixed(1) : 'no edge'}px`)
    await select(page)
    const h = await handleCenter(page)
    check('handle sits on the saved control point', h !== null && near(h.x, ctl.x, 2) && near(h.y, ctl.y, 2), JSON.stringify(h))
    check('merely loading + selecting leaves the pipeline clean', !(await isDirty(page)))
    await context.close()
  })

  // ── 7. Delete still works (also for a re-routed edge) ──
  await section('Delete removes the selected edge', async () => {
    const { context, page, calls } = await setup()
    await openCanvas(page)
    await select(page)
    await page.keyboard.press('Delete')
    await page.waitForTimeout(150)
    check('Delete removes the selected edge', await edge(page).count() === 0)
    check('deleting marks the pipeline dirty', await isDirty(page))
    await save(page)
    check('saved transitions list is empty', calls.put[0]?.body?.transitions?.length === 0)
    await context.close()

    const r = await setup()
    await openCanvas(r.page, 'Routed Pipeline')
    await select(r.page)
    await r.page.keyboard.press('Delete')
    await r.page.waitForTimeout(150)
    check('a re-routed edge can be deleted too', await edge(r.page).count() === 0)
    await r.context.close()
  })

  // ── 8. Moving a node keeps the edge attached and consistent ──
  await section('Node drag keeps the edge consistent', async () => {
    const { context, page } = await setup()
    await openCanvas(page)
    await select(page)
    const h0 = await handleCenter(page)
    if (h0) await drag(page, h0, 40, 120) // give it a custom route first
    const dBefore = await dAttr(page)
    const b0 = await box(page, 'b')
    await drag(page, { x: b0.x + 100, y: b0.y + 55 }, 0, 100) // grab the node body, move down 100
    const b1 = await box(page, 'b')
    check('node moved by the drag', near(b1.y - b0.y, 100, 2), `${(b1.y - b0.y).toFixed(1)}`)
    check('edge path updated after the node moved', (await dAttr(page)) !== dBefore)
    const end = await edge(page).locator('[data-pipeline-edge-hit]').evaluate((el) => {
      const m = el.getScreenCTM(), q = el.getPointAtLength(el.getTotalLength())
      return { x: m.a * q.x + m.c * q.y + m.e, y: m.b * q.x + m.d * q.y + m.f }
    })
    check('edge still ends at the moved node (left port, vertical centre)', near(end.x, b1.x, 3) && near(end.y, b1.y + b1.height / 2, 3), JSON.stringify(end))
    await select(page)
    const h1 = await handleCenter(page)
    check('handle is still on the re-routed edge after the node move', h1 !== null && (await distToPath(page, h1)) <= 3)
    check('node drag marks dirty', await isDirty(page))
    await context.close()
  })

  // ── 9. No conflict with canvas pan and node drag ──
  await section('No conflict with canvas pan and node drag', async () => {
    const { context, page } = await setup()
    await openCanvas(page)
    await select(page)
    const a0 = await box(page, 'a')
    // pan: drag on empty canvas, far from edge and nodes
    await drag(page, { x: 900, y: 150 }, 80, 50)
    const a1 = await box(page, 'a')
    check('dragging empty canvas still pans', near(a1.x - a0.x, 80, 2) && near(a1.y - a0.y, 50, 2), `${(a1.x - a0.x).toFixed(1)},${(a1.y - a0.y).toFixed(1)}`)
    check('pan alone does not dirty the pipeline', !(await isDirty(page)))
    check('pan on empty canvas deselects the edge', await edge(page).getAttribute('data-selected') !== 'true')
    // node drag
    const a2 = await box(page, 'a')
    await drag(page, { x: a2.x + 100, y: a2.y + 40 }, 30, 20)
    const a3 = await box(page, 'a')
    check('dragging a node moves only that node', near(a3.x - a2.x, 30, 2) && near(a3.y - a2.y, 20, 2))
    check('dragging a node does not select the edge', await edge(page).getAttribute('data-selected') !== 'true')
    // dragging the edge handle is not a pan
    await select(page)
    const h = await handleCenter(page)
    const aBefore = await box(page, 'a')
    if (h) await drag(page, h, -50, 40)
    const aAfter = await box(page, 'a')
    check('edge-handle drag neither pans nor moves nodes', near(aAfter.x, aBefore.x, 0.5) && near(aAfter.y, aBefore.y, 0.5))
    await context.close()
  })

  // ── 10. Zoom: control point is stored in canvas coordinates, not screen pixels ──
  await section('Handle drag is zoom-independent', async () => {
    const { context, page, calls } = await setup()
    await openCanvas(page)
    await page.mouse.move(900, 600)
    await page.mouse.wheel(0, -100) // zoom in one step
    await page.waitForTimeout(200)
    const a = await box(page, 'a')
    const scale = a.width / 200
    check('canvas is zoomed (scale != 1)', Math.abs(scale - 1) > 0.02, scale.toFixed(3))
    await select(page)
    const h0 = await handleCenter(page)
    if (h0) await drag(page, h0, 60, 60)
    await save(page)
    const c = calls.put[0]?.body?.transitions?.[0]?.control
    const exp = h0 && { x: (h0.x + 60 - a.x) / scale + 40, y: (h0.y + 60 - a.y) / scale + 80 }
    check('control is saved in canvas units under zoom (±2)', !!c && !!exp && near(c.x, exp.x, 2) && near(c.y, exp.y, 2), `${JSON.stringify(c)} vs ${JSON.stringify(exp)}`)
    await context.close()
  })

  // ── 11. Backward edges (target left of source): clean, loop-free routing ──
  const verdict = (name, v) => {
    check(`${name}: leaves the source port to the right`, v.leavesRight)
    check(`${name}: arrives at the target port from the left`, v.arrivesFromLeft)
    check(`${name}: no hook at the source port`, v.noHookAtStart)
    check(`${name}: no hook at the target port`, v.noHookAtEnd)
    check(`${name}: path does not cross itself`, v.crossings === 0, `${v.crossings} crossings`)
  }
  await section('Backward edge, automatic route', async () => {
    const { context, page, errors } = await setup()
    await openCanvas(page, 'Backward Pipeline')
    verdict('auto backward', await shape(page))
    check('auto backward: edge connects Gamma right port → Alpha left port', await (async () => {
      const v = await shape(page); return near(v.start[0], 800, 1) && near(v.start[1], 120, 1) && near(v.end[0], 40, 1) && near(v.end[1], 280, 1)
    })())
    check('auto backward: no page errors', errors.length === 0, errors.join(' | '))
    await context.close()
  })
  await section('Backward edge with a far control point', async () => {
    const { context, page } = await setup()
    await openCanvas(page, 'Backward Routed')
    const v = await shape(page)
    verdict('routed backward', v)
    const a = await box(page, 'a')
    check('routed backward: path passes through the saved control point', (await distToPath(page, { x: a.x - 40 + 340, y: a.y - 240 + 560 })) <= 3)
    await context.close()
    // drag the handle of an auto-routed backward edge far below the nodes
    const r = await setup()
    await openCanvas(r.page, 'Backward Pipeline')
    await select(r.page)
    const h = await handleCenter(r.page)
    if (h) await drag(r.page, h, -150, 260)
    verdict('dragged backward', await shape(r.page))
    const h1 = await handleCenter(r.page)
    check('dragged backward: edge passes through the dropped handle', h1 !== null && (await distToPath(r.page, h1)) <= 3)
    await r.context.close()
  })

  // ── 12. Double-click on the handle resets to the automatic route ──
  await section('Double-click on the handle resets the route', async () => {
    const { context, page, calls } = await setup()
    await openCanvas(page)
    const dAuto = await dAttr(page)
    await select(page)
    let h = await handleCenter(page)
    if (h) await drag(page, h, 50, 100)
    check('precondition: edge is re-routed', (await dAttr(page)) !== dAuto)
    h = await handleCenter(page)
    if (h) await page.mouse.dblclick(h.x, h.y)
    await page.waitForTimeout(200)
    check('double-click on the handle restores the automatic path', (await dAttr(page)) === dAuto)
    check('edge stays selected after the reset', await edge(page).getAttribute('data-selected') === 'true')
    check('reset leaves the pipeline dirty (change to save)', await isDirty(page))
    await save(page)
    const t = calls.put[0]?.body?.transitions?.[0]
    check('saved transition has no control point after the reset', !!t && (t.control === null || t.control === undefined), JSON.stringify(t?.control))
    await context.close()

    const r = await setup()
    await openCanvas(r.page, 'Backward Routed')
    await select(r.page)
    const hb = await handleCenter(r.page)
    if (hb) await r.page.mouse.dblclick(hb.x, hb.y)
    await r.page.waitForTimeout(200)
    verdict('reset backward', await shape(r.page))
    await r.context.close()
  })
} finally {
  await browser.close()
  await server.close()
  await rm(testDir, { recursive: true, force: true })
}
console.log(`\n${total - failures.length}/${total} checks passed`)
if (failures.length) process.exitCode = 1
