import { useMemo, useSyncExternalStore } from 'react'
import { create } from 'zustand'
import { getTheme, subscribeTheme } from './theme.js'

const STORAGE_KEY = 'ive.terminal-colors.v1'
export const ANSI_KEYS = [
  'black', 'red', 'green', 'yellow', 'blue', 'magenta', 'cyan', 'white',
  'brightBlack', 'brightRed', 'brightGreen', 'brightYellow', 'brightBlue', 'brightMagenta', 'brightCyan', 'brightWhite',
]
export const MAIN_COLOR_KEYS = ['background', 'foreground', 'cursor', 'selectionBackground']
const COLOR_KEYS = [...MAIN_COLOR_KEYS, ...ANSI_KEYS]

// The four main colors are the opaque sRGB equivalents of macOS Terminal profiles.
// For indexed output, use separate light and dark palettes.
const darkAnsi = [
  '#35424c', '#df6c5a', '#79be7e', '#e5c872', '#6d96b4', '#bd7bcd', '#7ccbcd', '#dee5eb',
  '#465c6d', '#ff9281', '#a2e3a8', '#ffdf91', '#67b5ed', '#d389e5', '#84dde0', '#e5eff5',
]
const lightAnsi = [
  '#2d3840', '#9c302a', '#32633b', '#725214', '#30547b', '#714672', '#226365', '#c1c8cc',
  '#506573', '#ae4035', '#367742', '#835f0c', '#306aa1', '#825083', '#28787b', '#f7f6ed',
]
function profile(background, foreground, cursor, selectionBackground, ansi) {
  return { background, foreground, cursor, selectionBackground,
    ...Object.fromEntries(ANSI_KEYS.map((key, index) => [key, ansi[index]])) }
}

const PRESETS = {
  // Clear Dark base colors with the pastel accents visible in the Codex TUI.
  'Codex · Clear Dark': profile('#212734', '#e6e6e6', '#929292', '#334e5e', [
    '#35424c', '#f38ba8', '#a6e3a1', '#f9e2af', '#89b4fa', '#f5c2e7', '#94e2d5', '#dee5eb',
    '#757982', '#f38ba8', '#a6e3a1', '#f9e2af', '#89b4fa', '#f5c2e7', '#94e2d5', '#f0f0f0',
  ]),
  Pro: profile('#000000', '#f4f4f4', '#606060', '#525252', darkAnsi),
  Homebrew: profile('#000000', '#28fe14', '#38fe27', '#0c2eee', darkAnsi),
  Novel: profile('#dfdbc3', '#4d2f2d', '#3a2322', '#878563', lightAnsi),
  Ocean: profile('#2b66c9', '#ffffff', '#ffffff', '#2986ff', darkAnsi),
}
export const TERMINAL_PROFILES = Object.keys(PRESETS)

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

function isColor(value) {
  return typeof value === 'string' && /^#[0-9a-f]{6}$/i.test(value)
}

function readPreference() {
  try {
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY))
    const custom = COLOR_KEYS.every(key => isColor(saved?.custom?.[key]))
      ? Object.fromEntries(COLOR_KEYS.map(key => [key, saved.custom[key]])) : null
    const name = saved?.name
    const valid = Object.hasOwn(PRESETS, name) || (name === 'custom' && custom !== null)
    return { name: valid ? name : 'app', custom }
  } catch {
    return { name: 'app', custom: null }
  }
}

export const useTerminalPreference = create(() => readPreference())

function savePreference(next) {
  useTerminalPreference.setState(next)
  try { localStorage.setItem(STORAGE_KEY, JSON.stringify(next)) } catch { /* use in memory */ }
}

export function selectTerminalProfile(name, currentColors) {
  const { custom } = useTerminalPreference.getState()
  if (name === 'custom' && !custom) {
    const initial = Object.fromEntries(COLOR_KEYS.map(key => [key, currentColors[key]]))
    savePreference({ name, custom: initial })
  } else {
    savePreference({ name, custom })
  }
}

export function setTerminalColor(key, value) {
  const { custom } = useTerminalPreference.getState()
  if (!custom || !COLOR_KEYS.includes(key) || !isColor(value)) return
  savePreference({ name: 'custom', custom: { ...custom, [key]: value } })
}

export function useTerminalColors() {
  const { name, custom } = useTerminalPreference()
  const appTheme = useSyncExternalStore(subscribeTheme, getTheme)
  const followTheme = name === 'app' ? appTheme : null
  return useMemo(() => {
    const colors = name === 'custom' ? custom : PRESETS[name]
    const resolved = colors || appColors(followTheme)
    return { ...resolved, cursorAccent: resolved.background, selectionForeground: resolved.foreground }
  }, [name, custom, followTheme])
}
