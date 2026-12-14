import { test } from 'node:test'
import assert from 'node:assert/strict'
import { projectPath, promptFor, readyAccounts, STARTERS } from '../src/lib/welcome.js'

test('new projects are immediate children of the selected start folder', () => {
  assert.equal(projectPath('/home/ive/Projekte/', '  Kleine Wünsche  '), '/home/ive/Projekte/Kleine Wünsche')
  assert.equal(projectPath(null, 'project'), null)
  for (const bad of ['', ' ', '.', '..', '.ssh', 'a/b', 'a\\b', 'c\u0000d', 'x\ny']) {
    assert.equal(projectPath('/home/ive', bad), null)
  }
})

test('an account must be active, verified, present and belong to this agent', () => {
  const valid = { type: 'oauth', cli_type: 'codex', id: 'my-account', status: 'active', credentials_present: true, credentials_verified_at: '2026-01-02' }
  const invalid = [{type:'api_key'}, {status:'authenticating'}, {id:null}, {credentials_present:false}, {credentials_verified_at:null}, {cli_type:'claude'}]
  assert.deepEqual(readyAccounts([valid, ...invalid.map(diff => ({ ...valid, ...diff }))], 'codex'), [valid])
})

test('code walkthrough uses a sample only if no prior project exists', () => {
  assert.match(promptFor('learn', true), /dieses Projekt/)
  assert.match(promptFor('learn', false), /JavaScript-Beispiel/)
  for (const id of ['game', 'site', 'own']) assert.equal(promptFor(id, false), STARTERS[id].text)
})
