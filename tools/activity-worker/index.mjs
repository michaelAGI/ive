// Write-only counter. Do not log request data or add identifying dimensions.
const iso = date => date.toISOString().slice(0, 10)

function periods(now) {
  const monday = new Date(now)
  monday.setUTCDate(now.getUTCDate() - (now.getUTCDay() + 6) % 7)
  const day = iso(now)
  return { day, week: iso(monday), month: day.slice(0, 7) + '-01' }
}

async function digest(key, start, token) {
  const input = new TextEncoder().encode([key, start, token].join('/'))
  const bytes = await crypto.subtle.digest('SHA-256', input)
  return Array.from(new Uint8Array(bytes), x => x.toString(16).padStart(2, '0')).join('')
}

function reply(status) {
  return new Response(null, { status, headers: { 'cache-control': 'no-store' } })
}

export async function count(request, db, now = new Date()) {
  const url = new URL(request.url)
  const terms = url.pathname === '/v1/terms'
  if ((!terms && url.pathname !== '/v1/active') || url.search) return reply(404)
  if (request.method !== 'POST') return reply(405)
  const headers = request.headers
  if (headers.has('origin') || headers.has('cookie') || headers.has('referer')) return reply(403)
  if (headers.get('content-type') !== 'application/json' || headers.has('content-encoding')) return reply(415)
  const size = Number(headers.get('content-length'))
  if (!Number.isInteger(size) || size <= 0 || size > 224) return reply(413)
  if (terms) {
    // The user submits the same fixed license declaration each time.
    // Only the server's UTC day and the aggregate number of submissions persist.
    const declaration = '{"terms":"Apache-2.0"}'
    if (size !== declaration.length) return reply(400)
    try {
      if (await request.text() !== declaration) return reply(400)
    } catch { return reply(400) }
    try {
      await db.batch([db.prepare(
        'INSERT INTO terms_daily (day, total) VALUES (?, 1) ON CONFLICT(day) DO UPDATE SET total=total+1'
      ).bind(iso(now))])
      return reply(204)
    } catch { return reply(503) }
  }
  let event
  try { event = await request.json() } catch { return reply(400) }
  const start = periods(now)
  if (!event || typeof event !== 'object' || Array.isArray(event) ||
      !Object.hasOwn(event, 'day') || !Object.hasOwn(event, 'date')) return reply(400)
  if (event.date !== start.day) return reply(409)
  const tokens = Object.entries(event).filter(([key]) => key !== 'date')
  if (tokens.some(([key, token]) => (key !== 'first' && !Object.hasOwn(start, key)) ||
      typeof token !== 'string' || !/^[0-9a-f]{32}$/.test(token))) return reply(400)
  if (new Set(tokens.map(([, value]) => value)).size !== tokens.length) return reply(400)

  // Values are random per interval, never based on a device or a user.
  // Expire past receipts on subsequent writes, leaving totals intact.
  try {
    const cleanup = Object.entries(start).map(([key, date]) =>
      db.prepare('DELETE FROM activity_receipts WHERE period = ? AND starts_on < ?').bind(key, date))
    const add = await Promise.all(tokens.map(async ([key, token]) => {
      if (key === 'first') {
        return db.prepare('INSERT OR IGNORE INTO activity_first (digest, first_day) VALUES (?, ?)')
          .bind(await digest(key, 'once', token), start.day)
      }
      return db.prepare('INSERT OR IGNORE INTO activity_receipts (period, starts_on, digest) VALUES (?, ?, ?)')
        .bind(key, start[key], await digest(key, start[key], token))
    }))
    await db.batch([...cleanup, ...add])
    return reply(204)
  } catch {
    return reply(503)
  }
}

export default { fetch(request, env) { return count(request, env.DB) } }
