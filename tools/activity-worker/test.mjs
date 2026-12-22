import { test } from 'node:test'
import assert from 'node:assert/strict'
import { DatabaseSync } from 'node:sqlite'
import { readFileSync } from 'node:fs'
import { count } from './index.mjs'

function database() {
  const sql = new DatabaseSync(':memory:')
  sql.exec(readFileSync(new URL('schema.sql', import.meta.url), 'utf8'))
  return {
    prepare: text => ({ bind: (...params) => () => sql.prepare(text).run(...params) }),
    batch(statements) {
      sql.exec('BEGIN')
      try { statements.forEach(s => s()); sql.exec('COMMIT') }
      catch (e) { sql.exec('ROLLBACK'); throw e }
    },
    rows: table => sql.prepare('SELECT * FROM ' + table + ' ORDER BY 1, 2').all().map(row => ({...row})),
  }
}

const first = { date: '2026-12-27', day: 'a'.repeat(32), week: 'b'.repeat(32), month: 'c'.repeat(32), first: '0'.repeat(32) }
const send = async (db, event, opts = {}) => {
  const method = opts.method || 'POST'
  const body = method === 'POST' ? (opts.body ?? JSON.stringify(event)) : undefined
  const request = new Request('https://counter.test' + (opts.path || '/v1/active'), {
    method, body, headers: { 'content-type': 'application/json', 'content-length': String(body?.length || 0), ...opts.headers }
  })
  const response = await count(request, db, new Date(opts.date || event.date))
  assert.equal(await response.text(), '')
  assert.equal(response.headers.get('access-control-allow-origin'), null)
  return response.status
}

test('one count per receipt, even with concurrent retries and a lost acknowledgement', async () => {
  const db = database()
  await Promise.all(Array.from({ length: 10 }, async () => assert.equal(await send(db, first), 204)))
  assert.deepEqual(db.rows('activity_counts'), [
    {period:'day', starts_on:'2026-12-27', total:1},
    {period:'month', starts_on:'2026-12-01', total:1},
    {period:'week', starts_on:'2026-12-21', total:1}
  ])
  assert.ok(!JSON.stringify(db.rows('activity_receipts')).includes(first.day))
  assert.equal(db.rows('activity_first').length, 1)
  assert.equal(await send(db, {...first, day:'d'.repeat(32), week:'e'.repeat(32), month:'f'.repeat(32), first:'1'.repeat(32)}), 204)
  assert.deepEqual(db.rows('activity_counts').map(r => r.total), [2,2,2])
  assert.equal(db.rows('activity_first').length, 2)
})

test('Monday, month and year boundaries, expired receipts, old totals preserved', async () => {
  const db = database()
  await send(db, first)
  await send(db, {...first, date:'2026-12-28', day:'1'.repeat(32), week:'2'.repeat(32)})
  await send(db, {date:'2027-01-01', day:'3'.repeat(32), month:'4'.repeat(32)})
  assert.deepEqual(db.rows('activity_counts').map(r => r.total), [1,1,1,1,1,1,1])
  assert.deepEqual(db.rows('activity_first').map(r => r.first_day), ['2026-12-27'])
  assert.deepEqual(db.rows('activity_receipts').map(r => r.starts_on), ['2027-01-01','2027-01-01','2026-12-28'])
  assert.equal(await send(db, first, {date:'2027-01-01'}), 409)
})

test('rejects unexpected data, browser requests and reads', async () => {
  const db = database()
  for (const change of [{code:'secret'},{id:'device'},{day:null},{week:'bad'},{day:[]},{day:undefined},{month:2}]) {
    assert.equal(await send(db, {...first,...change}), 400)
  }
  for (const opts of [{method:'GET'},{method:'OPTIONS'},{path:'/v1/active?id=123'},{body:'{'},{body:'X'.repeat(240)},
    {headers:{origin:'https://example.org'}},{headers:{cookie:'a=b'}},{headers:{'content-type':'text/plain'}}]) {
    assert.ok(await send(db,first,opts) >= 400)
  }
  assert.deepEqual(db.rows('activity_counts'), [])
  assert.equal(await send(null,first), 503)
})
