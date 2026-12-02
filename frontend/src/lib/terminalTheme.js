import { useMemo, useSyncExternalStore } from 'react'
import { getTheme, subscribeTheme } from './theme.js'
import { profile, profileColors, useTerminalPreference } from './terminalProfiles.js'
export { ANSI_KEYS, MAIN_COLOR_KEYS, TERMINAL_PROFILES, selectTerminalProfile, setTerminalColor, useTerminalPreference } from './terminalProfiles.js'

function appColors(theme) {
  const dark = theme === 'dark'
  const css = typeof document === 'undefined' ? null : getComputedStyle(document.documentElement)
  const token = (name, fallback) => css?.getPropertyValue('--x-' + name).trim() || fallback
  const background = token('surface-2', dark ? '#1d2027' : '#eef0f3')
  const foreground = token('ink', dark ? '#f4f6fa' : '#0e1014')
  const link = token('link', dark ? '#7a97ff' : '#1647ff')
  const red = token('danger', dark ? '#ef4444' : '#dc2626')
  const green = token('good', dark ? '#22c55e' : '#16a34a')
  const yellow = token('warning', dark ? '#f59e0b' : '#d97706')
  return profile(background, foreground, token('accent', dark ? '#4d74ff' : '#1647ff'),
    token('tint', dark ? '#1a2550' : '#e8edff'), [
      token('surface', dark ? '#15181d' : '#ffffff'), red, green, yellow, link, link, link, foreground,
      token('muted', dark ? '#9aa3b2' : '#6b7280'), red, green, yellow, link, link, link, foreground,
    ])
}

export function useTerminalColors() {
  const { name, custom } = useTerminalPreference()
  const appTheme = useSyncExternalStore(subscribeTheme, getTheme)
  const followTheme = name === 'app' ? appTheme : null
  return useMemo(() => {
    const colors = profileColors({ name, custom })
    const resolved = colors || appColors(followTheme)
    return { ...resolved, cursorAccent: resolved.background, selectionForeground: resolved.foreground }
  }, [name, custom, followTheme])
}
