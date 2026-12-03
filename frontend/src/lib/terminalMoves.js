// Terminals in and out of IVE. A terminal window outside IVE can be pulled
// into the tab bar, and a tab dragged out of the window continues in the
// Mac's Terminal. A running program cannot change its terminal, so the move
// is "end there, resume here": the folder moves, and Claude Code or Codex
// resume their conversation (backend/terminal_handoff.py decides what may move).
import { create } from 'zustand'
import useStore from '../state/store'
import { api } from './api'
import { t } from './i18n'
import { openShell } from './shellSession'
import './i18n/terminalMoves'

const POLL_MS = 4000

/** Terminals outside IVE, refreshed while someone is looking. */
export const useOutsideTerminals = create((set, get) => ({
  terminals: [],
  loaded: false,
  moving: null,
  leaving: {},            // tabs on their way to Terminal: { [sessionId]: true }
  async refresh() {
    try {
      const body = await api.listOutsideTerminals()
      set({ terminals: Array.isArray(body?.terminals) ? body.terminals : [], loaded: true })
    } catch {
      set({ loaded: true })
    }
    return get().terminals
  },
}))

let watchers = 0
let timer = null
function tick() {
  if (document.visibilityState === 'visible') useOutsideTerminals.getState().refresh()
}

/** Keep the list fresh while at least one view shows it. */
export function watchOutsideTerminals() {
  watchers += 1
  if (watchers === 1) {
    tick()
    timer = setInterval(tick, POLL_MS)
    window.addEventListener('focus', tick)
    document.addEventListener('visibilitychange', tick)
  }
  return () => {
    watchers -= 1
    if (watchers > 0) return
    clearInterval(timer)
    timer = null
    window.removeEventListener('focus', tick)
    document.removeEventListener('visibilitychange', tick)
  }
}

const notify = (notice) => useStore.getState().addNotification?.(notice)

/** End a terminal outside IVE and continue it in a new IVE tab. */
export async function pullInTerminal(terminal, { target = null } = {}) {
  if (!terminal?.id || useOutsideTerminals.getState().moving) return null
  useOutsideTerminals.setState({ moving: terminal.id })
  try {
    const result = await api.adoptOutsideTerminal(terminal.id)
    const session = result?.session
    if (!session?.id) throw new Error(t('moves.pullFailed'))
    openShell(session)
    if (target?.id && target.id !== session.id) useStore.getState().moveTab(session.id, target.id, target.position)
    // The backend runs the agent's resume command in the new tab's shell itself
    // (it survives a reload). Say so when Codex will ask which conversation.
    if (result.choose) notify({ type: 'info', message: t('moves.pickNotice') })
    useOutsideTerminals.setState((state) => ({ terminals: state.terminals.filter((item) => item.id !== terminal.id) }))
    return session
  } catch (error) {
    notify({ type: 'warning', message: error?.message || t('moves.pullFailed') })
    useOutsideTerminals.getState().refresh()
    return null
  } finally {
    useOutsideTerminals.setState({ moving: null })
  }
}

/** A notice's button that copies the command to run by hand. A notice with a
 *  button shows its whole text and names its session, so the command is never
 *  folded away. If copying fails the notice stays: the command can be read off it. */
const copyCommand = (command) => ({
  label: t('moves.copyCommand'),
  onClick: async () => {
    try { await navigator.clipboard.writeText(command) } catch { return false }
    return true
  },
})

const handingOut = new Map()

/** True while a session is on its way to Terminal: it can neither be closed nor moved again. */
export const isLeaving = (sessionId) => !!useOutsideTerminals.getState().leaving[sessionId]
/** The same for a component, which re-renders when the move starts and ends. */
export const useLeaving = (sessionId) => useOutsideTerminals((state) => !!state.leaving[sessionId])

/** End an IVE terminal and continue it in a new Terminal window. */
export function handOutSession(sessionId) {
  if (!sessionId) return Promise.resolve(false)
  if (handingOut.has(sessionId)) return handingOut.get(sessionId)
  const operation = (async () => {
    const session = useStore.getState().sessions[sessionId]
    const setLeaving = (on) => useOutsideTerminals.setState((state) => {
      const leaving = { ...state.leaving }
      if (on) leaving[sessionId] = true
      else delete leaving[sessionId]
      return { leaving }
    })
    // IVE waits until Terminal really runs it (a few seconds for an agent).
    setLeaving(true)
    try {
      const result = await api.handOutSession(sessionId)
      useStore.getState().setSessionArchived(sessionId, 1)
      useStore.getState().closeTab(sessionId)
      // `choose`: Codex shows its own list in Terminal instead of continuing one conversation.
      notify({ type: 'success', message: t(result?.choose ? 'moves.handedOutPick'
        : result?.kind && result.kind !== 'shell' ? 'moves.handedOutAgent' : 'moves.handedOut',
        { name: session?.name || t('moves.terminal'), app: result?.app || 'Terminal' }) })
      return true
    } catch (error) {
      // The backend names the command when the agent did not continue by itself.
      const command = typeof error?.body?.command === 'string' ? error.body.command : ''
      notify({ type: 'warning', message: error?.message || t('moves.handOutFailed'),
        ...(command ? { sessionId, action: copyCommand(command) } : {}) })
      return false
    } finally {
      setLeaving(false)
    }
  })()
  handingOut.set(sessionId, operation)
  operation.finally(() => handingOut.delete(sessionId))
  return operation
}

// Why the backend did not continue a pulled-in terminal's agent by itself.
const MOVE_NOTICES = { in_use: 'moves.inUse', maybe_open: 'moves.maybeOpen', by_hand: 'moves.byHand' }

/** The backend did not continue a pulled-in terminal's agent itself (the
 *  terminal was already in use, the conversation may be open in another
 *  Codex, or the shell was not ready): say how to continue by hand. */
export function handleMoveNotice(data) {
  const text = MOVE_NOTICES[data?.reason]
  if (!text || typeof data.command !== 'string' || !data.command) return
  const reason = `terminal_move_${data.reason}`
  const store = useStore.getState()
  if (store.notifications?.some((n) => n.sessionId === data.session_id && n.reason === reason)) return
  notify({ sessionId: data.session_id, type: 'warning', reason,
    message: t(text, { command: data.command }), action: copyCommand(data.command) })
}

/** True when a pointer position lies outside the IVE window. */
export function outsideWindow(x, y) {
  // innerWidth/innerHeight are already past the last pixel of the window.
  return x < 0 || y < 0 || x >= window.innerWidth || y >= window.innerHeight
}
