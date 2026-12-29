import { getSessionDisplayStatus, isShellSession } from './sessionStatus.js'
import { isVisibleSession } from './visibleSessions.js'

// Compare the store snapshots on either side of one live event. A turn may
// end via status, a Stop hook or Codex recovery. The later session_idle is a
// throttled oversight notification and can also mean "still at the prompt".
export function finishedSessionWork(before, after, event) {
  if (!before.sessionStateSynced || event.interrupted) return false
  const id = event.session_id
  const previous = before.sessions[id]
  if (!isVisibleSession(previous) || !getSessionDisplayStatus(previous, before.sessionStarted).isWorking) return false

  const shell = isShellSession(previous)
  if (event.type === 'exit') {
    // Closing a shell, a crash or an exit after the final idle is not another completed turn.
    return !shell && event.code === 0 && event.classification !== 'crashed'
  }
  if (shell) {
    // A shell's unknown activity also displays as Done. Only explicit idle counts.
    if (event.type !== 'status' || event.terminal_activity !== 'idle') return false
  } else if (event.type === 'session_state') {
    if (event.state !== 'idle') return false
  } else if (event.type !== 'status' || event.status !== 'idle') {
    return false
  }
  const current = after.sessions[id]
  return isVisibleSession(current) && getSessionDisplayStatus(current, after.sessionStarted).state === 'done'
}

// GET /sessions can see the finished turn before the next socket sample.
// Check what the store actually accepted, after its stale-response guards.
// A snapshot spanning a reconnect is a new baseline, never a notification.
export function completionsOnRefresh(socket, before, after) {
  if (!socket || socket !== before.ws || socket !== after.ws || !after.sessionStateSynced) return []
  return Object.values(after.sessions).filter(row => row !== before.sessions[row.id] &&
    finishedSessionWork(before, after, {
      type: 'status', session_id: row.id, status: row.status, terminal_activity: row.terminal_activity,
    }))
}
