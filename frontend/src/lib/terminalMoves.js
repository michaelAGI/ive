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

const handingOut = new Map()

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
      notify({ type: 'success', message: t(result?.kind && result.kind !== 'shell' ? 'moves.handedOutAgent' : 'moves.handedOut',
        { name: session?.name || t('moves.terminal'), app: result?.app || 'Terminal' }) })
      return true
    } catch (error) {
      notify({ type: 'warning', message: error?.message || t('moves.handOutFailed') })
      return false
    } finally {
      setLeaving(false)
    }
  })()
  handingOut.set(sessionId, operation)
  operation.finally(() => handingOut.delete(sessionId))
  return operation
}

/** True when a pointer position lies outside the IVE window. */
export function outsideWindow(x, y) {
  // innerWidth/innerHeight are already past the last pixel of the window.
  return x < 0 || y < 0 || x >= window.innerWidth || y >= window.innerHeight
}
