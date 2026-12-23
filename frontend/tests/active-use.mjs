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

async function open({ lang = 'en', width = 1280, choice = 'ask', local = true, locked = false,
                      accepted = false, fail = '', theme = 'light', height = 760, first = false } = {}) {
  const f = await createTourFixture(browser, {
    width, height, theme, timeout: 6000,
    settings: { ui_language: lang, product_tour_version: first ? '0' : '2' },
    workspaces: [{ id:'w', name:'Orbit', path:'/isolated/app' }],
    sessions: [{ id:'s1', workspace_id:'w', name:'Fix sign-in', cli_type:'codex', status:'idle',
      agentState:'idle', pty_alive:true, session_type:'worker', archived:0, tags:[] }],
    storage: {
      'ive.ui-language': lang,
      'ive.experience-mode.v1': { mode: lang === 'de' ? 'chat' : 'dev' },
      'ive.terminal-colors.v1': { name: 'app', custom:null },
      'ive.operator-desk': { activeWorkspaceId:'w', activeSessionId:'s1', openTabs:['s1'], showHome:false, sessionFocus:true },
    },
  })
  const p = f.page
  const state = { choice, locked, counted: null, terms: accepted ? 'Apache-2.0' : null }
  const calls = []
  let failure = fail
  await p.route('**/api/whoami', r => r.fulfill({ json:{ actor_kind:local ? 'localhost' : 'owner_device',
    is_local_owner:local, mode:'full', label:'Isolated test' } }))
  await p.route('**/api/activity', async r => {
    const method = r.request().method()
    const body = method === 'GET' ? null : r.request().postDataJSON()
    calls.push({ method, body })
    if (failure === method) {
      failure = ''
      return r.fulfill({ status:503, json:{error:'Unavailable'} })
    }
    if (method === 'PUT') {
      if (body.terms) state.terms = body.terms
      if (body.choice !== 'keep') state.choice = body.choice
    }
    if (method === 'POST' && state.choice === 'on' && state.terms) state.counted = new Date().toISOString().slice(0,10)
    return r.fulfill({ json:{...state} })
  })
  await p.goto('http://ive-guide.test/#session-s1')
  const start = p.locator('[data-desktop-start]')
  const workspace = p.locator(width < 768 ? '[data-phone-session-head]' : '[data-notification-bell]:visible')
  if (local && !accepted) await start.waitFor()
  else await workspace.waitFor()
  return { ...f, calls, state, p, start, workspace, filter:p.locator('.ive-sidebar-filter input') }
}

async function opened(f) {
  await f.workspace.waitFor()
  await f.p.waitForFunction(() => !document.querySelector('[data-connection-notice]'))
  assert.equal(await f.start.count(), 0)
}
async function work(f) {
  await f.filter.click()
  await f.p.clock.fastForward(11_000)
  await f.filter.press('F')
  await f.p.clock.fastForward(3_200)
}
const writes = f => f.calls.filter(c=>c.method!=='GET')
async function shot(f,name) {
  if (out) await f.p.screenshot({path:out+'/'+engine.name()+'-'+name+'.png'})
}

for (const lang of ['en', 'de']) {
  test('one startup decision, no interrupt during work, and later change in '+lang, async () => {
    const f = await open({ lang, width:lang === 'de' ? 1000 : 1280, theme:lang === 'de' ? 'light' : 'dark' })
    const { p, calls, start, filter } = f
    try {
      const expected = lang === 'de' ? 'off' : 'on'
      await start.getByRole('heading', {name:lang==='de' ? 'IVE starten' : 'Start IVE'}).waitFor()
      assert.equal(await f.workspace.count(), 0)
      assert.equal(await filter.count(), 0)
      assert.equal(await start.locator('.ive-start-actions button').count(),1)
      assert.equal(await start.locator('[data-enable-activity]').isChecked(),false)
      assert.equal(await start.locator('[data-local-confirmation]').isChecked(),false)
      await shot(f,'start-'+lang)
      await p.keyboard.press('Escape')
      await p.keyboard.press('Enter')
      assert.equal(await start.count(),1)
      await start.locator('summary').first().click()
      assert.match(await start.locator('pre').first().textContent(), /Apache License[\s\S]*Version 2\.0/)
      assert.match(await start.locator('pre').last().textContent(), /AIFOREU GmbH/)
      await shot(f,'terms-'+lang)
      await start.locator('summary').first().click()
      await start.locator('summary').last().click()
      assert.match(await start.locator('details[open]').textContent(),/Cloudflare/)
      await start.locator('summary').last().click()
      assert.deepEqual(writes(f),[])
      if (expected==='on') await start.locator('[data-enable-activity]').check()
      await start.getByRole('button',{name:lang==='de'?'Bestätigung senden und starten':'Send acceptance and start'}).click()
      await opened(f)
      await p.clock.install()
      await p.clock.fastForward(120_000)
      assert.deepEqual(writes(f),[{method:'PUT',body:{terms:'Apache-2.0',choice:expected,send:true}}])
      await work(f)
      await work(f)
      assert.equal(await filter.evaluate(el => document.activeElement === el), true)
      assert.equal(await p.locator('.ive-activity-notice').count(),0)
      assert.equal(f.state.choice,expected)
      assert.deepEqual(calls.filter(c=>c.method==='POST').map(c=>c.body), expected==='off' ? [] : [{}])
      await p.reload()
      await opened(f)
      await p.getByRole('button',{name:/^(Settings|Einstellungen)$/}).first().click()
      await p.locator('[data-settings-nav="general-settings"]').click()
      const toggle = p.locator('[data-activity-setting] [role="switch"]')
      await toggle.waitFor()
      assert.equal(await toggle.getAttribute('aria-checked'), String(expected==='on'))
      await shot(f,'settings-'+lang)
      await toggle.click()
      await p.locator('[data-activity-setting] [aria-checked="'+String(expected!=='on')+'"]').waitFor()
      assert.equal(f.state.choice, expected==='off' ? 'on' : 'off')
      await p.reload()
      await opened(f)
      await work(f)
      assert.equal(calls.filter(c=>c.method==='POST').length,1)
      assert.equal(calls.filter(c=>c.body?.terms).length,1)
      assert.deepEqual(f.errors,[])
      assert.equal(f.unexpected.filter(r=>r.reason?.includes('external')).length,0)
    } finally { await f.context.close() }
  })
}

for(const options of [{choice:'on'},{choice:'off'}, {locked:true,choice:'off'}]) {
  test('upgrade keeps the local preference '+JSON.stringify(options), async () => {
    const f=await open(options)
    try{
      const buttons=f.start.locator('.ive-start-actions button')
      assert.equal(await buttons.count(),1)
      await buttons.click()
      await opened(f)
      assert.deepEqual(writes(f),[{method:'PUT',body:{terms:'Apache-2.0',choice:'keep',send:false}}])
      assert.equal(f.state.choice,options.choice)
      await f.p.reload()
      await opened(f)
      await f.p.clock.install()
      await work(f)
      assert.equal(f.calls.filter(c=>c.method==='POST').length,options.choice==='on'?1:0)
    }finally{await f.context.close()}
  })
}

for (const options of [{local:false},{width:390,local:false},{accepted:true,locked:true,choice:'off'},{accepted:true,width:390,choice:'on'}]) {
  test('no activity from excluded context '+JSON.stringify(options), async () => {
    const f = await open(options)
    try {
      await opened(f)
      await f.p.clock.install()
      if (!options.width) await work(f)
      else { await f.p.mouse.click(100, 220); await f.p.clock.fastForward(15_000); await f.p.mouse.click(100,220) }
      await f.p.clock.fastForward(5000)
      if (!options.local && !options.accepted) assert.equal(f.calls.length,0)
      assert.equal(writes(f).length,0)
    } finally { await f.context.close() }
  })
}

for (const fail of ['GET','PUT']) {
  test('connection error and recovery '+fail, async()=>{
    const f=await open({fail})
    try{
      if(fail==='PUT') await f.start.getByRole('button',{name:'Send acceptance and start'}).click()
      await f.start.getByRole('alert').waitFor()
      assert.equal(await f.workspace.count(),0)
      assert.equal(f.state.terms,null)
      if(fail==='GET') await f.start.getByRole('button',{name:'Try again'}).click()
      await f.start.getByRole('button',{name:'Send acceptance and start'}).click()
      await opened(f)
      assert.equal(f.state.choice,'off')
      assert.equal(f.calls.filter(c=>c.method==='POST').length,0)
    }finally{await f.context.close()}
  })
}

test('a fresh profile sees the license before onboarding, one click starts setup',async()=>{
  const f=await open({first:true,lang:'de'})
  try{
    const guide=f.p.locator('[data-ive-onboarding]').getByRole('dialog')
    assert.equal(await guide.count(),0)
    await f.start.getByRole('button',{name:'Bestätigung senden und starten'}).click()
    await guide.waitFor()
    assert.equal(await f.start.count(),0)
    assert.deepEqual(writes(f),[{method:'PUT',body:{terms:'Apache-2.0',choice:'off',send:true}}])
    assert.equal(f.data.settings.product_tour_version,'0')
  }finally{await f.context.close()}
})

test('an earlier decision in another window is recognized without a second click',async()=>{
  const f=await open()
  try{
    f.state.terms='Apache-2.0'
    f.state.choice='off'
    await f.p.evaluate(()=>window.dispatchEvent(new Event('focus')))
    await opened(f)
    assert.deepEqual(writes(f),[])
  }finally{await f.context.close()}
})

test('local acceptance is available offline and also clears an unsaved activity choice',async()=>{
  const f=await open()
  try{
    await f.start.locator('[data-enable-activity]').check()
    await f.start.getByLabel('Keep my acceptance on this Mac only').check()
    assert.equal(await f.start.locator('[data-enable-activity]').isChecked(),false)
    assert.equal(await f.start.locator('[data-enable-activity]').isDisabled(),true)
    assert.match(await f.start.textContent(),/Nothing is sent to the counter/)
    await shot(f,'local-only')
    assert.deepEqual(writes(f),[])
    await f.start.getByRole('button',{name:'Accept and start'}).click()
    await opened(f)
    await f.p.reload()
    await opened(f)
    await f.p.clock.install()
    await work(f)
    assert.deepEqual(writes(f),[{method:'PUT',body:{terms:'Apache-2.0',choice:'off',send:false}}])
  }finally{await f.context.close()}
})

test('small Mac window, language, keyboard, and no default activity consent',async()=>{
  const f=await open({width:490,height:480})
  try{
    await f.start.getByRole('button',{name:'Deutsch'}).click()
    await f.start.getByRole('heading',{name:'IVE starten'}).waitFor()
    await shot(f,'narrow-de')
    assert.ok(await f.start.locator('.ive-start-actions').evaluate(el=>el.getBoundingClientRect().bottom<=innerHeight))
    await f.start.locator('summary').first().click()
    assert.ok(await f.p.locator('.ive-start').evaluate(e=>e.scrollWidth<=e.clientWidth+1))
    await f.start.locator('summary').first().click()
    await f.start.getByRole('button',{name:'Bestätigung senden und starten'}).focus()
    await f.p.keyboard.press('Enter')
    await opened(f)
    assert.equal(f.state.choice,'off')
  }finally{await f.context.close()}
})
