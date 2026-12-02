import { useEffect, useRef, useState } from 'react'
import { appliedScheme, cssTokens } from '../../lib/cssTokens'
import { subscribeTheme } from '../../lib/theme'

let mermaidModule = null
let nextRender = Promise.resolve()

const FALLBACK = {
  surface: '#FFFFFF', ink: '#16181A', accent: '#1647FF', muted: '#8A8F98', 'surface-2': '#F3F2EF', bg: '#F4F5F6',
}

// Mermaid keeps one global configuration. Every render reads the current
// tokens, so a diagram drawn after a profile change uses that profile.
function themeVariables() {
  const t = cssTokens(FALLBACK)
  return {
    darkMode: appliedScheme() === 'dark',
    background: t.bg,
    primaryColor: t.surface,
    primaryTextColor: t.ink,
    primaryBorderColor: t.accent,
    lineColor: t.muted,
    secondaryColor: t['surface-2'],
    tertiaryColor: t.bg,
    fontFamily: 'ui-monospace, monospace',
    fontSize: '12px',
  }
}

function renderMermaid(id, code, isCurrent) {
  // Initialization changes Mermaid's global config. Keep it paired with the
  // corresponding render and skip outdated requests from rapid palette edits.
  const result = nextRender.then(async () => {
    if (!isCurrent()) return
    mermaidModule ??= import('mermaid').then(m => m.default)
    const mermaid = await mermaidModule
    if (!isCurrent()) return
    mermaid.initialize({ startOnLoad: false, theme: 'base', themeVariables: themeVariables() })
    return mermaid.render(id, code)
  })
  nextRender = result.catch(() => {})
  return result
}

let renderCounter = 0

export default function MermaidBlock({ code }) {
  const ref = useRef(null)
  const [svg, setSvg] = useState('')
  const [error, setError] = useState(null)
  // Bumped on every theme or terminal-profile change, also between two dark
  // profiles, so visible diagrams are drawn again in the new colors.
  const [paletteVersion, setPaletteVersion] = useState(0)
  useEffect(() => subscribeTheme(() => setPaletteVersion(v => v + 1)), [])

  useEffect(() => {
    let cancelled = false
    const id = `mermaid-${++renderCounter}`
    ;(async () => {
      try {
        const result = await renderMermaid(id, code, () => !cancelled)
        if (result && !cancelled) {
          setSvg(result.svg)
          setError(null)
        }
      } catch (e) {
        if (!cancelled) {
          setError(e.message || 'Mermaid render failed')
          setSvg('')
        }
        // Clean up failed render element
        document.getElementById(id)?.remove()
      }
    })()
    return () => { cancelled = true }
  }, [code, paletteVersion])

  if (error) {
    return (
      <div className="my-2 p-2 border border-x-accent-ink/30 rounded-md bg-x-accent-ink/10 text-[11px] text-x-accent-ink">
        <div className="font-medium mb-1 text-x-accent-ink/80">Mermaid error</div>
        {error}
        <pre className="mt-1 font-mono text-x-faint whitespace-pre-wrap">{code}</pre>
      </div>
    )
  }

  if (!svg) {
    return <div className="my-2 h-16 bg-x-surface-2 rounded animate-pulse" />
  }

  return (
    <div
      ref={ref}
      className="my-2 p-3 bg-x-surface-2 border border-x-line-subtle rounded-md overflow-x-auto [&_svg]:max-w-full"
      dangerouslySetInnerHTML={{ __html: svg }}
    />
  )
}
