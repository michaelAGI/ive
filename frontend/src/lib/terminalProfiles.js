import { create } from 'zustand'
import { COLOR_KEYS, PRESETS } from './terminalPalettes.js'
export { ANSI_KEYS, MAIN_COLOR_KEYS, TERMINAL_PROFILES, profile } from './terminalPalettes.js'

const STORAGE_KEY = 'ive.terminal-colors.v1'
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

export function profileColors({ name, custom }) {
  return name === 'custom' ? custom : PRESETS[name] || null
}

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
