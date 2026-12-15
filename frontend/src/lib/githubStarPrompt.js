// Only an elapsed duration, then "shown", ever leaves this function for storage.
// In particular, never persist the time of an event or inspect what was typed.
export const STAR_PROMPT_KEY = 'ive.github-star.v1'
export const STAR_PROMPT_AFTER_MS = 20 * 60_000
const IDLE_MS = 60_000
const QUIET_MS = 3_000
const SAVE_MS = 15_000

// Count time between nearby interactions, never the age of a window or a job.
// No timer runs before the threshold. Another tab can finish the same prompt.
export function watchGitHubStarPrompt({ canShow, show }, win = window) {
  const doc = win.document
  const foreground = () => doc.visibilityState === 'visible' && doc.hasFocus()
  function read() {
    try {
      const value = win.localStorage.getItem(STAR_PROMPT_KEY)
      if (value === 'shown') return null
      const ms = Number(value)
      return Number.isFinite(ms) && ms >= 0 ? Math.min(ms, STAR_PROMPT_AFTER_MS) : 0
    } catch { return null }
  }

  let saved = read()
  if (saved === null) return
  let pending = 0, last = null, timer
  const controller = new AbortController()
  const { signal } = controller
  function stop() {
    win.clearTimeout(timer)
    controller.abort()
  }
  function save() {
    if (!pending || signal.aborted) return
    const current = read()
    if (current === null) return stop()
    saved = Math.min(STAR_PROMPT_AFTER_MS, current + Math.round(pending))
    pending = 0
    try { win.localStorage.setItem(STAR_PROMPT_KEY, String(saved)) } catch { stop() }
  }
  function pause() {
    win.clearTimeout(timer)
    last = null
    save()
  }
  function offer() {
    if (!foreground() || !canShow()) return
    if (read() === null) return stop()
    // Claim it before rendering. If storage is unavailable, avoid a recurring ask.
    try { win.localStorage.setItem(STAR_PROMPT_KEY, 'shown') } catch { return stop() }
    stop()
    show()
  }
  function activity(event) {
    if (!event.isTrusted || event.repeat || !foreground()) return
    const now = win.performance.now()
    if (last !== null && now - last <= IDLE_MS && saved < STAR_PROMPT_AFTER_MS) pending += now - last
    last = now
    if (pending >= SAVE_MS || saved + pending >= STAR_PROMPT_AFTER_MS) save()
    if (saved < STAR_PROMPT_AFTER_MS || signal.aborted) return
    win.clearTimeout(timer)
    timer = win.setTimeout(offer, QUIET_MS)
  }
  // The shell handles shortcuts (including Escape to close the bell) on window.
  for (const type of ['keydown', 'pointerdown', 'wheel', 'input']) {
    win.addEventListener(type, activity, { capture: true, passive: true, signal })
  }
  doc.addEventListener('visibilitychange', pause, { signal })
  win.addEventListener('blur', pause, { signal })
  win.addEventListener('pagehide', pause, { signal })
  win.addEventListener('storage', event => {
    if (event.key !== STAR_PROMPT_KEY) return
    const current = read()
    if (current === null) stop()
    else saved = current
  }, { signal })
  return () => { pause(); stop() }
}
