import { useId, useSyncExternalStore } from 'react'
import { Check, Monitor, Moon, Palette, Sun } from 'lucide-react'
import { getThemePreference, setTheme, subscribeTheme } from '../../lib/theme'
import { contrastRatio } from '../../lib/terminalChrome'
import { PRESETS } from '../../lib/terminalPalettes'
import {
  selectTerminalProfile, setTerminalColor, useTerminalColors, useTerminalPreference,
} from '../../lib/terminalTheme'

const themes = [
  { value: 'light', label: 'Hell', icon: Sun, background: '#ffffff', foreground: '#0e1014' },
  { value: 'dark', label: 'Dunkel', icon: Moon, background: '#0e1014', foreground: '#f4f6fa' },
  { value: 'system', label: 'System', icon: Monitor },
]
const choices = [
  ...themes,
  ...Object.entries(PRESETS).map(([value, { background, foreground }]) => ({
    value, label: value.split(' · ')[0], background, foreground,
  })),
  { value: 'custom', label: 'Eigene', icon: Palette },
]

export default function WelcomeColors({ disabled }) {
  const group = useId()
  const theme = useSyncExternalStore(subscribeTheme, getThemePreference)
  const name = useTerminalPreference(state => state.name)
  const colors = useTerminalColors()
  const selected = name === 'app' ? theme : name

  function choose(value) {
    if (themes.some(theme => theme.value === value)) setTheme(value)
    else selectTerminalProfile(value, colors)
  }

  return (
    <fieldset className="ive-welcome-colors" disabled={disabled}>
      <legend className="sr-only">Farbschema für IVE und Terminal</legend>
      <div className="ive-welcome-schemes">
        {choices.map(({ value, label, icon: Icon, background, foreground }) => {
          const title = Object.hasOwn(PRESETS, value) ? value : label
          return (
            <label key={value} title={title} style={{ backgroundColor: background, color: foreground }}>
              <input type="radio" name={group} aria-label={title} value={value}
                checked={selected === value} onChange={() => choose(value)} />
              {Icon && <Icon size={15} aria-hidden="true" />}
              <span>{label}</span>
              {selected === value && <Check className="ive-welcome-check" size={15} strokeWidth={2.5} aria-hidden="true" />}
            </label>
          )
        })}
      </div>
      {name === 'custom' && <>
        <div className="ive-welcome-custom">
          {[['background', 'Hintergrund'], ['foreground', 'Text'], ['blue', 'Akzent']].map(([key, label]) => (
            <label key={key}>
              <input type="color" value={colors[key]} onChange={event => setTerminalColor(key, event.target.value)} />
              {label}
            </label>
          ))}
        </div>
        {contrastRatio(colors.background, colors.foreground) < 4.5 &&
          <p role="status">Für besser lesbaren Terminaltext wähle mehr Kontrast zum Hintergrund.</p>}
      </>}
    </fieldset>
  )
}
