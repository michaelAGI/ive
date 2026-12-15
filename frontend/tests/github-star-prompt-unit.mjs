import assert from 'node:assert/strict'
import { test } from 'node:test'
import { STAR_PROMPT_KEY, STAR_PROMPT_AFTER_MS, watchGitHubStarPrompt } from '../src/lib/githubStarPrompt.js'
import { notificationDuration, unseenAttentionCount } from '../src/lib/notificationPresentation.js'
import { restorableNotifications } from '../src/lib/operatorDesk.js'

// Trusted input without ever passing the observer a key or text.
function fixture(initial = '0') {
  let now = 0, value = initial, timer, shown = 0, blocked = false
  const handlers = new Map()
  function addEventListener(type, handler, { signal }) {
    handlers.set(type, handler)
    signal.addEventListener('abort', () => handlers.delete(type))
  }
  const win = {
    document: { visibilityState: 'visible', hasFocus: () => true, addEventListener },
    performance: { now: () => now },
    localStorage: {
      getItem: key => { assert.equal(key, STAR_PROMPT_KEY); return value },
      setItem: (key, next) => { assert.equal(key, STAR_PROMPT_KEY); value = next },
    },
    addEventListener,
    setTimeout: (fn, delay) => { timer = { fn, at: now + delay }; return 1 },
    clearTimeout: () => { timer = null },
  }
  return {
    win, handlers,
    start: () => watchGitHubStarPrompt({ canShow: () => !blocked, show: () => shown++ }, win),
    tick(ms) {
      now += ms
      if (timer && timer.at <= now) { const { fn } = timer; timer = null; fn() }
    },
    input: (type = 'keydown', event = { isTrusted: true }) => handlers.get(type)?.(event),
    get value() { return value },
    get shown() { return shown },
    block: flag => { blocked = flag },
  }
}

test('twenty active minutes accumulate across sessions, wait for a pause, and only show once', () => {
  const f = fixture()
  assert.equal(STAR_PROMPT_AFTER_MS, 20 * 60_000)
  for (let session = 0; session < 2; session++) {
    const cleanup = f.start()
    f.input('pointerdown')
    for (let i = 0; i < 20; i++) { f.tick(30_000); f.input('wheel') }
    assert.equal(Number(f.value), (session + 1) * 600_000)
    if (!session) { cleanup(); f.tick(86_400_000) }
  }
  f.tick(2_900); f.input('input'); f.tick(2_900)
  assert.equal(f.shown, 0)
  f.tick(100)
  assert.equal(f.shown, 1)
  assert.equal(f.value, 'shown')
  assert.equal(f.handlers.size, 0)
  assert.equal(f.start(), undefined)
})

test('idle gaps, hidden windows, blur and synthetic events earn no time', () => {
  const f = fixture()
  const cleanup = f.start()
  f.input(); f.tick(90_000); f.input()
  f.tick(10_000); f.input(); f.input('blur')
  f.tick(5_000); f.input('input', { isTrusted: false })
  f.tick(5_000); f.input(); f.input('visibilitychange')
  f.win.document.visibilityState = 'hidden'
  f.tick(20_000); f.input(); f.tick(20_000); f.input()
  f.win.document.visibilityState = 'visible'
  f.win.document.hasFocus = () => false
  f.tick(20_000); f.input(); f.tick(20_000); f.input()
  cleanup()
  assert.equal(f.value, '10000')
  assert.equal(f.shown, 0)
  assert.equal(f.handlers.size, 0)
})

test('a dialog, lost focus or an unmount defers the prompt without spending it', () => {
  const f = fixture(String(STAR_PROMPT_AFTER_MS))
  const cleanup = f.start()
  f.block(true); f.input(); f.tick(3_000)
  f.block(false); f.input(); f.input('blur'); f.tick(3_000)
  f.input(); cleanup(); f.tick(3_000)
  assert.equal(f.shown, 0)
  f.start(); f.input(); f.tick(3_000)
  assert.equal(f.shown, 1)
})

test('another tab or unavailable storage cannot trigger a duplicate', () => {
  for (const reason of ['other tab', 'no storage', 'read only']) {
    const f = fixture(String(STAR_PROMPT_AFTER_MS))
    if (reason === 'no storage') Object.defineProperty(f.win, 'localStorage', { get() { throw Error('unavailable') } })
    f.start(); f.input()
    if (reason === 'read only') f.win.localStorage.setItem = () => { throw Error('full') }
    if (reason === 'other tab') {
      f.win.localStorage.setItem(STAR_PROMPT_KEY, 'shown')
      f.input('storage', { key: STAR_PROMPT_KEY })
    }
    f.tick(3_000)
    assert.equal(f.shown, 0)
    assert.equal(f.handlers.size, 0)
  }
})

test('the optional suggestion never adds a badge or reappears after a reload', () => {
  const notice = { type: 'info', reason: 'github_star', timestamp: Date.now() }
  assert.equal(notificationDuration(notice), 15_000)
  assert.equal(unseenAttentionCount([{ ...notice, shelved: true }]), 0)
  assert.deepEqual(restorableNotifications([notice]), [])
})
