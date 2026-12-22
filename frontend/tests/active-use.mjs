import assert from 'node:assert/strict'
import { test, before, after } from 'node:test'
import { chromium, webkit } from 'playwright'
import { mkdir } from 'node:fs/promises'
import { createTourFixture } from './interactive-onboarding-fixture.mjs'

const engine = process.env.IVE_QA_BROWSER === 'webkit' ? webkit : chromium
const out = process.env.IVE_SHOT_DIR
let browser
before(async () => { browser = await engine.launch(); if (out) await mkdir(out, { recursive:true }) })
after(async () => browser?.close())

async function open({ lang = 'en', width = 1280, choice = 'ask', local = true, locked = false } = {}) {
  const f = await createTourFixture(browser, {
    width, height: 760, timeout: 5000,
    settings: { ui_language: lang, product_tour_version: '2' },
    workspaces: [{ id:'w', name:'Orbit', path:'/isolated/app' }],
    sessions: [{ id:'s1', workspace_id:'w', name:'Fix sign-in', cli_type:'codex', status:'idle',
      agentState:'idle', pty_alive:true, session_type:'worker', archived:0, tags:[] }],
    storage: {
      'ive.experience-mode.v1': { mode: lang === 'de' ? 'chat' : 'dev' },
      'ive.terminal-colors.v1': { name: lang === 'de' ? 'Codex · Clear Dark' : 'app', custom:null },
      'ive.operator-desk': { activeWorkspaceId:'w', activeSessionId:'s1', openTabs:['s1'], showHome:false, sessionFocus:true },
    },
  })
  const p = f.page
  const state = { choice, locked, counted: null }
  const calls = []
  await p.route('**/api/whoami', r => r.fulfill({ json:{ actor_kind:local ? 'localhost' : 'owner_device',
    is_local_owner:local, mode:'full', label:'Isolated test' } }))
  await p.route('**/api/activity', async r => {
    const method = r.request().method()
    const body = method === 'GET' ? null : r.request().postDataJSON()
    calls.push({ method, body })
    if (method === 'PUT') state.choice = body.choice
    const offered = method === 'POST' && !!body.offer && state.choice === 'ask'
    if (offered) state.choice = 'off'
    if (method === 'POST' && !body.offer && state.choice === 'on') state.counted = new Date().toISOString().slice(0,10)
    return r.fulfill({ json:{...state, offered} })
  })
  await p.goto('http://ive-guide.test/#session-s1')
  await p.locator(width < 768 ? '[data-phone-session-head]' : '[data-notification-bell]:visible').waitFor()
  await p.waitForFunction(() => !document.querySelector('[data-connection-notice]'))
  await p.clock.install()
  return { ...f, calls, state, p, notice:p.locator('.ive-activity-notice'), filter:p.locator('.ive-sidebar-filter input') }
}

async function work(f) {
  await f.filter.click()
  await f.p.clock.fastForward(11_000)
  await f.filter.press('F')
  await f.p.clock.fastForward(3_200)
}

for (const lang of ['en', 'de']) {
  test('one-time choice in '+lang+' and settings, only active after consent', async () => {
    const f = await open({ lang, width:lang === 'de' ? 860 : 1280 })
    const { p, calls, notice, filter } = f
    try {
      await p.clock.fastForward(120_000)
      assert.equal(calls.filter(c => c.method !== 'GET').length, 0)
      await work(f)
      await notice.waitFor()
      assert.equal(await filter.evaluate(el => document.activeElement === el), true)
      assert.deepEqual(calls.filter(c => c.method !== 'GET'), [{ method:'POST', body:{offer:true} }])
      assert.ok(await notice.evaluate(el => el.scrollWidth <= el.clientWidth && el.getBoundingClientRect().right <= innerWidth))
      if (out) await p.screenshot({path:out+'/'+engine.name()+'-activity-'+lang+'.png'})
      await notice.getByRole('button', { name:lang==='de' ? 'Nein danke' : 'Allow' }).click()
      await notice.waitFor({state:'hidden'})
      await work(f)
      await work(f)
      assert.equal(f.state.choice, lang==='de' ? 'off' : 'on')
      assert.deepEqual(calls.filter(c=>c.method==='POST' && !c.body.offer).map(c=>c.body), lang==='de' ? [] : [{}])
      await p.reload()
      await p.getByRole('button',{name:/^(Settings|Einstellungen)$/}).first().click()
      await p.locator('[data-settings-nav="general-settings"]').click()
      const toggle = p.locator('[data-activity-setting] [role="switch"]')
      await toggle.waitFor()
      assert.equal(await toggle.getAttribute('aria-checked'), String(lang==='en'))
      if (out) await p.screenshot({path:out+'/'+engine.name()+'-settings-'+lang+'.png'})
      await toggle.click()
      await p.locator('[data-activity-setting] [aria-checked="'+String(lang!=='en')+'"]').waitFor()
      assert.equal(f.state.choice, lang==='de' ? 'on' : 'off')
      await p.reload()
      await work(f)
      assert.equal(await notice.count(), 0)
      assert.equal(calls.filter(c=>c.method==='POST' && c.body.offer).length, 1)
      assert.equal(calls.filter(c=>c.method==='POST' && !c.body.offer).length, 1)
      assert.equal(f.unexpected.filter(r=>r.reason?.includes('external')).length, 0)
    } finally { await f.context.close() }
  })
}

for (const options of [{local:false}, {locked:true,choice:'off'}, {width:390}]) {
  test('no activity from excluded context '+JSON.stringify(options), async () => {
    const f = await open(options)
    try {
      if (!options.width) await work(f)
      else { await f.p.mouse.click(100, 220); await f.p.clock.fastForward(15_000); await f.p.mouse.click(100,220) }
      await f.p.clock.fastForward(5000)
      assert.equal(await f.notice.count(),0)
      assert.equal(f.calls.filter(c=>c.method!=='GET').length,0)
    } finally { await f.context.close() }
  })
}
