// Canvases, Mermaid and separate documents (Picture-in-Picture) cannot read the
// app's CSS variables. Resolve the current --x-* values here and call again from
// subscribeTheme(), which also fires when only the terminal profile changes.

const COLOR = /^(#[0-9a-f]{3,8}|rgba?\([^)]*\))$/i

/** { key: fallback } → { key: current value of --x-key, else fallback } */
export function cssTokens(fallbacks, root = document.documentElement) {
  const style = getComputedStyle(root)
  return Object.fromEntries(Object.entries(fallbacks).map(([key, fallback]) => {
    const value = style.getPropertyValue('--x-' + key).trim()
    // Canvas and Mermaid only take plain colors, not color-mix() expressions.
    return [key, COLOR.test(value) ? value : fallback]
  }))
}

/** "dark" | "light" as applied by the theme runtime. */
export function appliedScheme(root = document.documentElement) {
  return root.dataset.theme === 'dark' ? 'dark' : 'light'
}
