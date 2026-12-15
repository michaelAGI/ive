import { notificationSessionId } from './operatorDesk.js'

// Only group notices with identical recovery semantics. Keep action/Undo
// notifications separate so no callback or session-specific decision is lost.
export function groupNotifications(notifications) {
  const groups = [], hooks = []
  for (const notice of notifications) {
    if (notice.reason === 'codex_hooks_untrusted') hooks.push(notice)
    else groups.push({ key: notice.id, notices: [notice], kind: 'single' })
  }
  if (hooks.length) groups.push({ key: 'codex-hooks', notices: hooks, kind: 'hooks' })
  return groups.sort((a,b) => Math.max(...b.notices.map(n=>n.timestamp||0)) - Math.max(...a.notices.map(n=>n.timestamp||0)))
}

export function affectedSessions(notices, sessions) {
  return [...new Set(notices.map(notificationSessionId).filter(Boolean))].map(id=>sessions[id]).filter(Boolean)
}

const ATTENTION_TYPES = new Set(['warning','error','auth_failed','plan_ready','blueprint_ready','permission','memory_sync_conflict','distill_error','mcp_parse_error'])

// Recovery and approval notices still wait for you, but under the bell:
// they leave the screen like any other notice and keep the bell's badge.
export function needsAttention(notice) {
  return !!notice?.action || ATTENTION_TYPES.has(notice?.type) || notice?.reason === 'codex_hooks_untrusted'
}

// Every notice leaves the screen after a short time and moves to the bell.
// A hidden queued notification does not start its timer until it renders.
export function notificationDuration(notice) {
  if (notice?.reason === 'github_star') return 15000
  if (needsAttention(notice)) return 12000
  return notice?.type === 'success' ? 5000 : 8000
}

// Notices shown under the bell, newest first. Inline quick-action types
// live in the QuickActions bar and never reach the bell.
export function bellNotifications(notifications, inlineTypes = new Set()) {
  return (notifications || []).filter((n) => n && !inlineTypes.has(n.type))
}

// The badge counts notices that still wait for you and were not opened yet.
export function unseenAttentionCount(notifications) {
  return (notifications || []).filter((n) => n?.shelved && !n.seen && needsAttention(n)).length
}

// Preserve the complete message behind Details; never discard an error or path.
export function notificationPreview(message, limit = 130) {
  const text = String(message ?? '').trim()
  const flat = text.replace(/\s+/g, ' ')
  if (flat.length <= limit) return { preview: flat, detail: '' }
  const first = flat.match(/^.{12,}?[.!?](?:\s|$)/)?.[0]?.trim()
  if (first && first.length <= limit) return { preview: first, detail: text }
  const head = flat.slice(0, limit - 1)
  const boundary = head.lastIndexOf(' ')
  return { preview: `${head.slice(0, boundary > limit / 2 ? boundary : head.length)}…`, detail: text }
}
