// Only timing stays in memory. Never inspect the key, text, target or coordinates.
export const ACTIVE_MS = 10_000
const IDLE_MS = 60_000
const RETRY_MS = 5 * 60_000

export function watchActiveUse({ status, report }, win = window) {
  if (!status?.terms || status.locked || status.choice !== 'on') return
  const doc = win.document
  const controller = new AbortController()
  const { signal } = controller
  const foreground = () => doc.visibilityState === 'visible' && doc.hasFocus()
  let busy = false, previous = null, date, retryAt = 0
  const pause = () => { previous = null }
  const stop = () => { pause(); controller.abort() }
  const run = async () => {
    if (busy || signal.aborted || !foreground()) return
    busy = true
    try {
      const state = await report()
      if (state && (state.choice !== 'on' || state.counted === date)) {
        if (state.choice !== 'on') stop()
        else status = state
        retryAt = 0
      } else retryAt = win.performance.now() + RETRY_MS
    } catch { retryAt = win.performance.now() + RETRY_MS }
    finally { busy = false }
  }
  function interact(event) {
    if (!event.isTrusted || event.repeat || !foreground() || busy) return
    const now = win.performance.now()
    const today = new win.Date().toISOString().slice(0, 10)
    if (status.counted === today || now < retryAt) return
    if (today !== date || previous === null || now - previous > IDLE_MS) {
      pause()
      date = today
      previous = now
      return
    }
    if (now - previous < ACTIVE_MS) return
    previous = null
    run()
  }
  for (const type of ['keydown', 'pointerdown', 'wheel', 'input']) {
    win.addEventListener(type, interact, { capture: true, passive: true, signal })
  }
  win.addEventListener('blur', pause, { signal })
  win.addEventListener('pagehide', pause, { signal })
  doc.addEventListener('visibilitychange', pause, { signal })
  return stop
}
