import { isTauri, invokeNative } from './platform.js'

// The Mac app shows its startup screen before this UI loads. Hand it the
// current colors, so the next start already looks like the chosen profile
// (the native side accepts only plain #rrggbb values and dark/light).
const KEYS = ['bg', 'ink', 'muted', 'faint', 'accent']
let last = ''
let timer = null

export function toHex(value) {
  const text = String(value || '').trim().toLowerCase()
  if (/^#[0-9a-f]{6}$/.test(text)) return text
  if (/^#[0-9a-f]{3}$/.test(text)) return '#' + [...text.slice(1)].map((c) => c + c).join('')
  const rgb = text.match(/^rgba?\(\s*(\d{1,3})[,\s]+(\d{1,3})[,\s]+(\d{1,3})\s*[,/)]/)
  if (rgb) return '#' + rgb.slice(1, 4).map((n) => Math.min(255, Number(n)).toString(16).padStart(2, '0')).join('')
  return null
}

export function startupPalette(style, scheme) {
  const palette = {}
  for (const key of KEYS) {
    const color = toHex(style.getPropertyValue('--x-' + key))
    if (!color) return null
    palette[key] = color
  }
  return { ...palette, scheme: scheme === 'dark' ? 'dark' : 'light' }
}

export function rememberStartupColors(root = document.documentElement) {
  if (!isTauri()) return
  clearTimeout(timer)
  // Profile edits arrive in bursts (color pickers); store the settled result.
  timer = setTimeout(() => {
    const palette = startupPalette(getComputedStyle(root), root.dataset.theme)
    const key = palette && JSON.stringify(palette)
    if (!key || key === last) return
    last = key
    invokeNative('remember_startup_colors', { colors: palette }).catch(() => { last = '' })
  }, 400)
}
