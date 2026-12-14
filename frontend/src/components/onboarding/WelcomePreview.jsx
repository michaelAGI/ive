import { Sparkle } from 'lucide-react'
import { useTerminalColors, useTerminalPreference } from '../../lib/terminalTheme'
import IveMark from '../ui/IveMark'

export function WelcomeCat() {
  return (
    <svg viewBox="0 0 124 78" className="ive-welcome-cat" aria-hidden="true"
      fill="var(--cat-fur)" stroke="var(--cat-ink)" strokeWidth="2.8" strokeLinecap="round" strokeLinejoin="round">
      <path d="M22 64Q14 53 22 35L20 10Q20 4 26 7L45 18Q61 13 79 18L98 7Q104 4 104 10L102 35Q110 53 102 64Z" />
      <path d="M28 27L27 15L37 22ZM96 27L97 15L87 22Z" stroke="none" fill="var(--cat-blush)" />
      <path d="M54 18l2 7m6-8v10m8-9-2 7" stroke="var(--cat-patch)" strokeWidth="4" />
      <g fill="var(--cat-blush)" stroke="none">
        <ellipse cx="36" cy="50" rx="7" ry="3.5" />
        <ellipse cx="88" cy="50" rx="7" ry="3.5" />
      </g>
      <path d="M43 40v4m38-4v4" strokeWidth="5" className="ive-welcome-eyes" />
      <path d="M54 47q3 6 8 0 5 6 8 0M5 41l10 3M5 55l10-2m94-9 10-3m-10 12 10 2" fill="none" />
      <path d="M25 67c0-14 21-14 21 0 0 10-21 10-21 0ZM78 67c0-14 21-14 21 0 0 10-21 10-21 0Z" />
    </svg>
  )
}

// A decorative example only. The colors come from the same hook as xterm.
export default function WelcomePreview({ message }) {
  const colors = useTerminalColors()
  const name = useTerminalPreference(state => state.name)
  return (
    <div className="ive-welcome-preview" aria-hidden="true">
      <Sparkle className="ive-welcome-star" size={18} />
      <Sparkle className="ive-welcome-star" size={12} />
      <Sparkle className="ive-welcome-star" size={22} />
      <WelcomeCat key={name === 'app' ? colors.background : name} />
      <div className="ive-welcome-window">
        <div className="ive-welcome-titlebar">
          <span /><span /><span />
          <b><IveMark size={18} />IVE</b>
        </div>
        <div className="ive-welcome-prompt" style={{ backgroundColor: colors.background, color: colors.foreground }}>
          <b>❯</b><span>{message}</span><i style={{ backgroundColor: colors.cursor }} />
        </div>
      </div>
    </div>
  )
}
