import { useEffect, useRef, useState } from 'react'
import { Import, Loader2, SquareTerminal } from 'lucide-react'
import ProviderLogo from '../ui/ProviderLogo'
import useEscapeToClose from '../../hooks/useEscapeToClose'
import { useT } from '../../lib/i18n'
import { outsideWindow, pullInTerminal, useOutsideTerminals, watchOutsideTerminals } from '../../lib/terminalMoves'

const homePath = (path) => String(path || '').replace(/^\/Users\/[^/]+(?=\/|$)/, '~')

// The tab bar's door to terminal windows outside IVE: a list of them, each
// draggable into the tab bar (or brought in with a click).
export default function OutsideTerminals({ targetAt, onTarget }) {
  const t = useT()
  const terminals = useOutsideTerminals((s) => s.terminals)
  const moving = useOutsideTerminals((s) => s.moving)
  const [open, setOpen] = useState(false)
  const [ghost, setGhost] = useState(null)
  const panel = useRef(null)
  const button = useRef(null)
  const dragging = useRef(null)
  const movable = terminals.filter((item) => item.movable).length
  useEffect(() => watchOutsideTerminals(), [])
  // A drag ends cleanly however it is interrupted: the list closes, the row
  // disappears (the window was closed outside) or the pointer capture is lost.
  useEffect(() => {
    if (!ghost && !dragging.current) return
    if (!open || !terminals.some((item) => item.id === dragging.current?.terminal.id)) finish()
  }, [open, terminals])
  useEffect(() => {
    if (!ghost) return
    const stop = () => { if (dragging.current) finish() }
    window.addEventListener('pointercancel', stop)
    window.addEventListener('blur', stop)
    return () => { window.removeEventListener('pointercancel', stop); window.removeEventListener('blur', stop) }
  }, [ghost])
  useEffect(() => {
    if (open) useOutsideTerminals.getState().refresh()
  }, [open])
  useEffect(() => {
    if (!open) return
    const onPointer = (event) => {
      if (dragging.current || panel.current?.contains(event.target) || button.current?.contains(event.target)) return
      setOpen(false)
    }
    document.addEventListener('pointerdown', onPointer, true)
    return () => document.removeEventListener('pointerdown', onPointer, true)
  }, [open])
  useEscapeToClose(open, () => { setOpen(false); button.current?.focus() })

  const label = movable ? t('moves.titleCount', { count: movable }) : t('moves.title')
  const finish = () => {
    dragging.current = null
    setGhost(null)
    onTarget?.(null)
  }
  const bringIn = async (terminal, target) => {
    setOpen(false)
    await pullInTerminal(terminal, { target })
  }

  return (
    <div className="ive-outside">
      <button ref={button} type="button" data-chrome-button data-outside-terminals
        className="ive-header-btn ive-outside-button" aria-label={label} title={label}
        aria-expanded={open} aria-controls="ive-outside-terminals" onClick={() => setOpen((value) => !value)}>
        {moving ? <Loader2 size={15} aria-hidden="true" className="animate-spin" /> : <Import size={15} aria-hidden="true" />}
        {movable > 0 && <span className="ive-bell-badge" aria-hidden="true">{movable > 9 ? '9+' : movable}</span>}
      </button>
      {open && (
        <section ref={panel} id="ive-outside-terminals" className="ive-outside-panel" role="dialog"
          aria-label={t('moves.title')} data-ive-popover>
          <h2>{t('moves.title')}</h2>
          {terminals.length === 0
            ? <p className="ive-outside-empty">{t('moves.empty')}</p>
            : <ul>
              {terminals.map((terminal) => {
                const name = terminal.kind === 'shell' ? t('moves.shell') : terminal.label
                const pick = terminal.movable && terminal.choose
                const detail = `${terminal.app} · ${!terminal.movable ? terminal.reason : pick ? t('moves.pick') : homePath(terminal.cwd)}`
                return (
                  <li key={terminal.id} data-outside-terminal={terminal.id}
                    className={`${terminal.movable ? 'is-movable' : 'is-stuck'}${ghost?.id === terminal.id ? ' is-dragging' : ''}`}
                    onPointerDown={(event) => {
                      if (!terminal.movable || event.button !== 0 || event.target.closest('button')) return
                      dragging.current = { terminal, pointerId: event.pointerId, startX: event.clientX, startY: event.clientY, active: false }
                      event.currentTarget.setPointerCapture(event.pointerId)
                    }}
                    onPointerMove={(event) => {
                      const drag = dragging.current
                      if (!drag || drag.pointerId !== event.pointerId) return
                      if (!drag.active && Math.hypot(event.clientX - drag.startX, event.clientY - drag.startY) >= 5) drag.active = true
                      if (!drag.active) return
                      event.preventDefault()
                      const overPanel = panel.current?.contains(document.elementFromPoint(event.clientX, event.clientY))
                      setGhost({ id: terminal.id, x: event.clientX, y: event.clientY, label: `${name} · ${terminal.folder}`, armed: !overPanel && !outsideWindow(event.clientX, event.clientY) })
                      onTarget?.(overPanel ? null : targetAt?.(event.clientX, event.clientY) || null)
                    }}
                    onPointerUp={(event) => {
                      const drag = dragging.current
                      if (!drag || drag.pointerId !== event.pointerId) return
                      const target = targetAt?.(event.clientX, event.clientY) || null
                      const overPanel = panel.current?.contains(document.elementFromPoint(event.clientX, event.clientY))
                      finish()
                      if (drag.active && !overPanel && !outsideWindow(event.clientX, event.clientY)) bringIn(terminal, target)
                    }}
                    onPointerCancel={finish}
                    onLostPointerCapture={() => { if (dragging.current) setTimeout(() => { if (dragging.current) finish() }, 0) }}>
                    <span className="ive-outside-icon" aria-hidden="true">
                      {terminal.kind === 'claude' || terminal.kind === 'codex'
                        ? <ProviderLogo provider={terminal.kind} className="w-4 h-4" />
                        : <SquareTerminal size={16} />}
                    </span>
                    <span className="ive-outside-text">
                      <strong>{name} · {terminal.folder}</strong>
                      <span className={pick ? 'ive-outside-note' : undefined} title={detail}>{detail}</span>
                    </span>
                    {terminal.movable && (
                      <button type="button" className="ive-outside-bring" disabled={!!moving}
                        aria-label={t('moves.bringInNamed', { label: name, folder: terminal.folder })}
                        onClick={() => bringIn(terminal, null)}>
                        {moving === terminal.id ? <Loader2 size={13} aria-hidden="true" className="animate-spin" /> : t('moves.bringIn')}
                      </button>
                    )}
                  </li>
                )
              })}
            </ul>}
          <p className="ive-outside-hint">{t('moves.hint')}</p>
        </section>
      )}
      {ghost && (
        <div className={`ive-outside-ghost${ghost.armed ? ' is-armed' : ''}`} style={{ left: ghost.x + 12, top: ghost.y + 10 }}
          role="status" aria-live="polite">
          <span>{ghost.label}</span>
          {ghost.armed && <small>{t('moves.releaseIn')}</small>}
        </div>
      )}
    </div>
  )
}
