import { useId } from 'react'
import { useT } from '../../lib/i18n'
import '../../lib/i18n/shell'
import {
  ANSI_KEYS, MAIN_COLOR_KEYS, selectTerminalProfile, setTerminalColor,
  TERMINAL_PROFILES, useTerminalColors, useTerminalPreference,
} from '../../lib/terminalTheme'

export default function TerminalThemeSetting() {
  const t = useT()
  const id = useId()
  const name = useTerminalPreference(s => s.name)
  const colors = useTerminalColors()
  const colorInput = (key, label) => (
    <label key={key} className="inline-flex cursor-pointer items-center gap-1.5 text-xs text-x-ink-secondary">
      <input type="color" value={colors[key]} onChange={event => setTerminalColor(key, event.target.value)}
        className="h-6 w-7 shrink-0 cursor-pointer rounded border border-x-line bg-x-surface p-0.5 focus-visible:outline-x-accent" />
      {label}
    </label>
  )
  return (
    <div className="space-y-2" data-terminal-theme-setting="">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <label htmlFor={id} className="text-xs font-medium text-x-ink">{t('terminalColors.title')}</label>
        <select id={id} aria-describedby={id + '-scope'} value={name} onChange={event => selectTerminalProfile(event.target.value, colors)}
          className="max-w-full rounded-md border border-x-line bg-x-surface-2 px-2 py-1 text-xs text-x-ink-secondary focus:border-x-accent focus:outline-none focus:ring-[3px] focus:ring-x-focus">
          <option value="app">{t('terminalColors.follow')}</option>
          {TERMINAL_PROFILES.map(preset => <option key={preset}>{preset}</option>)}
          <option value="custom">{t('terminalColors.custom')}</option>
        </select>
      </div>
      <p className="text-xs text-x-muted" id={id + '-scope'}>{t('terminalColors.scope')}</p>
      <div aria-label={t('terminalColors.preview')} role="img"
        className="rounded-md border border-x-line px-3 py-2 font-mono text-xs leading-relaxed"
        style={{ backgroundColor: colors.background, color: colors.foreground }}>
        <div><span style={{ color: colors.green }}>~</span> % git status --short</div>
        <div><span style={{ color: colors.red }}> M</span> <span style={{ backgroundColor: colors.selectionBackground, color: colors.selectionForeground }}>README.md</span></div>
        <div>% <span aria-hidden="true" style={{ backgroundColor: colors.cursor }}>&nbsp;</span></div>
      </div>
      {name === 'custom' && <>
        <div className="flex flex-wrap gap-x-4 gap-y-2">
          {MAIN_COLOR_KEYS.map(key => colorInput(key, t('terminalColors.' + key)))}
        </div>
        <details className="text-xs text-x-ink-secondary">
          <summary className="cursor-pointer">{t('terminalColors.ansi')}</summary>
          <div className="mt-2 grid grid-cols-[repeat(auto-fit,minmax(min(100%,7rem),1fr))] gap-2">
            {ANSI_KEYS.map((key, index) => {
              const color = t('terminalColors.' + ANSI_KEYS[index % 8])
              return colorInput(key, index < 8 ? color : t('terminalColors.bright', { color }))
            })}
          </div>
        </details>
      </>}
    </div>
  )
}
