import assert from 'node:assert/strict'
import { test } from 'node:test'
import { completionsOnRefresh, finishedSessionWork } from '../src/lib/sessionCompletion.js'

const shell = { id: 's', cli_type: 'shell', pty_alive: true, terminal_activity: 'working', status: 'running' }
const agent = { id: 's', cli_type: 'codex', pty_alive: true, agentState: 'working', status: 'running' }
const done = { status: 'idle', agentState: 'idle' }
const terminalDone = { ...done, terminal_activity: 'idle' }
const status = { type: 'status', status: 'idle', pty_alive: true }
const idle = { type: 'session_state', state: 'idle' }
const exit = { type: 'exit', code: 0, classification: 'clean' }
function finished(session, change, event, extra = {}) {
  const snapshot = row => ({ sessions: { s: row }, sessionStateSynced: true, activeSessionId: 's', ...extra })
  return finishedSessionWork(snapshot(session), snapshot({ ...session, ...change }), { session_id: 's', ...event })
}

test('the selected terminal and background terminals sound once at a real working to idle transition', () => {
  const event = { ...status, terminal_activity: 'idle' }
  for (const activeSessionId of ['s', 'other', null]) {
    assert.equal(finished(shell, terminalDone, event, { activeSessionId }), true)
    assert.equal(finished({ ...shell, ...terminalDone }, terminalDone, event, { activeSessionId }), false)
  }
  assert.equal(finished({ ...shell, cli_type: undefined, session_type: 'shell' }, terminalDone, event), true)
})

test('opening, waiting, reconnecting, losing activity information and closing a shell stay quiet', () => {
  const event = { ...status, terminal_activity: 'idle' }
  for (const terminal_activity of [undefined, 'unknown', 'idle', 'waiting']) {
    assert.equal(finished({ ...shell, terminal_activity }, terminalDone, event), false)
  }
  for (const terminal_activity of [undefined, 'unknown', 'waiting', 'working']) {
    assert.equal(finished(shell, { ...done, terminal_activity }, { ...status, terminal_activity }), false)
  }
  assert.equal(finished(shell, terminalDone, event, { sessionStateSynced: false }), false)
  assert.equal(finished(shell, { ...terminalDone, pty_alive: false }, { ...event, pty_alive: false }), false)
  assert.equal(finished(shell, { status: 'exited', pty_alive: false }, exit), false)
})

test('a completed agent turn can arrive by hook, screen, transcript or status, without a second chime', () => {
  for (const source of ['hook', 'screen', 'codex_transcript']) {
    assert.equal(finished(agent, done, { ...idle, source }), true)
  }
  assert.equal(finished(agent, done, status), true)
  for (const event of [idle, status, { type: 'session_idle' }, exit]) {
    assert.equal(finished({ ...agent, ...done }, done, event), false)
  }
  assert.equal(finished(agent, { status: 'exited', pty_alive: false }, exit), true)
})

test('the first of polling and live status wins, independently for each terminal on the same connection', () => {
  const ws = {}
  const before = { ws, sessionStateSynced: true, sessions: { s: shell, a: { ...agent, id: 'a' } } }
  const after = { ...before, sessions: { s: { ...shell, ...terminalDone }, a: { ...before.sessions.a, ...done } } }
  const idleEvent = { ...status, session_id: 's', terminal_activity: 'idle' }
  assert.deepEqual(completionsOnRefresh(ws, before, after).map(s => s.id), ['s', 'a'])
  assert.equal(finishedSessionWork(after, after, idleEvent), false)
  const shellAlreadyIdle = { ...before, sessions: { ...before.sessions, s: after.sessions.s } }
  assert.equal(finishedSessionWork(before, shellAlreadyIdle, idleEvent), true)
  assert.deepEqual(completionsOnRefresh(ws, shellAlreadyIdle, after).map(s => s.id), ['a'])
  assert.deepEqual(completionsOnRefresh(ws, after, after), [])
  assert.deepEqual(completionsOnRefresh(null, before, after), [])
  assert.deepEqual(completionsOnRefresh({}, before, after), [])
  assert.deepEqual(completionsOnRefresh(ws, before, { ...after, sessionStateSynced: false }), [])
  assert.deepEqual(completionsOnRefresh(ws, { ...before, sessionStateSynced: false }, after), [])
  assert.deepEqual(completionsOnRefresh(ws, before, { ...after, sessions: {} }), [])
})

test('interruption, replay, failures and non-user sessions are not successful completions', () => {
  for (const event of [{ ...idle, interrupted: true }, { type: 'session_idle' }, { type: 'session_error' },
    { type: 'replay_done' }, { ...exit, code: 1 }, { ...exit, classification: 'crashed' }]) {
    assert.equal(finished(agent, done, event), false)
  }
  for (const flags of [{ status: 'replaying' }, { status: 'auth_failed' }, { attention: { kind: 'permission' } },
    { archived: true }, { read_only: true }, { session_type: 'commander' }, { session_type: 'brainstormer' }]) {
    assert.equal(finished({ ...agent, ...flags }, done, idle), false)
  }
  assert.equal(finished(agent, { ...done, attention: { kind: 'permission' } }, status), false)
  assert.equal(finished(agent, done, { ...idle, session_id: 'missing' }), false)
})
