import { SquareArrowOutUpRight } from 'lucide-react'
import useStore from '../../state/store'
import { useT } from '../../lib/i18n'
import '../../lib/i18n/terminalMoves'

// A session on its way to Terminal says so in its own view: the tab bar is
// hidden for a single chat, and the view offers no restart while it moves.
export default function LeavingNotice({ sessionId }) {
  const t = useT()
  const name = useStore((s) => s.sessions[sessionId]?.name)
  const text = t('moves.movingOut', { name: name || t('moves.terminal') })
  return (
    <p role="status" title={text} data-leaving-notice
      className="flex items-center gap-1.5 rounded-lg border border-x-line-strong bg-x-surface px-3 py-2 text-xs font-medium text-x-accent-ink">
      <SquareArrowOutUpRight size={14} aria-hidden="true" className="shrink-0" />
      <span className="truncate">{text}</span>
    </p>
  )
}
