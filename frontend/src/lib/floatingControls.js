// Styles for the Picture-in-Picture controller of the live preview. The PiP
// window is a separate document that cannot inherit the app's CSS variables, so
// the current surface colors are copied in on open and after every theme or
// terminal-profile change.
import { appliedScheme, cssTokens } from './cssTokens.js'
import { subscribeTheme } from './theme.js'

// Light IVE tokens, used only when a value cannot be read.
const FALLBACK = {
  bg: '#F4F5F6', surface: '#FFFFFF', 'surface-2': '#EBEDEF', ink: '#15171A', muted: '#4A4F55',
  line: '#DDE0E3', accent: '#1647FF', 'accent-ink': '#0E36C7', tint: '#EDF1FF', 'tint-line': '#A6B8FF',
}

const LAYOUT = `
  body { margin: 0; background: var(--x-bg); font-family: "Source Sans 3", system-ui, -apple-system, sans-serif; color: var(--x-ink); user-select: none; -webkit-user-select: none; }
  .row { display: flex; gap: 8px; padding: 10px; align-items: stretch; height: 100vh; box-sizing: border-box; }
  button { flex: 1; display: flex; align-items: center; justify-content: center; gap: 6px; padding: 8px 10px; border-radius: 6px; border: 1px solid var(--x-line); background: var(--x-surface); color: var(--x-ink); font-size: 11px; font-weight: 500; font-family: inherit; cursor: pointer; transition: background 80ms cubic-bezier(0.2,0,0,1); }
  button:hover { background: var(--x-surface-2); }
  button.rec { background: var(--x-surface-2); border-color: var(--x-line); color: var(--x-ink); }
  button.rec.active { background: var(--x-tint); border-color: var(--x-tint-line); color: var(--x-accent-ink); animation: pulse 1.1s infinite; }
  button.shot { background: var(--x-tint); border-color: var(--x-tint-line); color: var(--x-accent-ink); }
  button.shot:hover { background: var(--x-surface); }
  button:disabled { opacity: 0.4; cursor: not-allowed; }
  @keyframes pulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.65; } }
`

export function floatingTokenCss() {
  const tokens = cssTokens(FALLBACK)
  const vars = Object.entries(tokens).map(([key, value]) => `--x-${key}: ${value};`).join(' ')
  return `:root { color-scheme: ${appliedScheme()}; ${vars} }`
}

/**
 * Install the controller styles into `doc` and keep its colors in step with
 * the app. Returns a function that stops following theme changes.
 */
export function styleFloatingControls(doc) {
  const layout = doc.createElement('style')
  layout.textContent = LAYOUT
  const tokens = doc.createElement('style')
  tokens.dataset.iveTokens = ''
  const paint = () => { tokens.textContent = floatingTokenCss() }
  paint()
  doc.head.append(tokens, layout)
  return subscribeTheme(paint)
}
