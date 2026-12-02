const BLACK = '#000000'
const WHITE = '#ffffff'

function channels(hex) {
  return [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16))
}

function mix(base, other, amount) {
  const end = channels(other)
  return '#' + channels(base).map((value, i) =>
    Math.round(value + (end[i] - value) * amount).toString(16).padStart(2, '0')).join('')
}

function luminance(color) {
  const [r, g, b] = channels(color).map(channel => {
    const n = channel / 255
    return n <= 0.04045 ? n / 12.92 : ((n + 0.055) / 1.055) ** 2.4
  })
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

export function contrastRatio(first, second) {
  const a = luminance(first)
  const b = luminance(second)
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05)
}

export function schemeForBackground(color) {
  // At this luminance pure black and white have equal contrast.
  return luminance(color) < Math.sqrt(0.0525) - 0.05 ? 'dark' : 'light'
}

export function terminalChrome(colors) {
  const bg = colors.background
  const dark = schemeForBackground(bg) === 'dark'
  const pole = dark ? WHITE : BLACK
  // On midtones, layer panels away from the text to preserve contrast.
  const lum = luminance(bg)
  const layer = lum > 0.08 && lum < 0.40 ? (dark ? BLACK : WHITE) : pole
  const surface = mix(bg, layer, 0.04)
  const raised = mix(bg, layer, 0.08)
  const peak = dark ? Math.max : Math.min
  const backdrop = peak(lum, luminance(raised))
  function readable(color, ratio = 4.5) {
    for (let step = 0; step < 100; step += 2) {
      const candidate = step ? mix(color, pole, step / 100) : color
      const value = luminance(candidate)
      const contrast = dark ? (value + 0.05) / (backdrop + 0.05) : (backdrop + 0.05) / (value + 0.05)
      if (contrast >= ratio) return candidate
    }
    return pole
  }

  // Blend diff rows only as far as the surfaces used for the text contrast check.
  function diffTint(hue, strength) {
    for (let percent = strength; percent > 0; percent--) {
      const tinted = mix(surface, hue, percent / 100)
      const value = luminance(tinted)
      if (dark ? value <= backdrop : value >= backdrop) return tinted
    }
    return surface
  }

  const ink = readable(colors.foreground)
  const accent = readable(colors.blue)
  const onAccent = schemeForBackground(accent) === 'dark' ? WHITE : BLACK
  return {
    bg, surface, 'surface-2': raised, ink,
    muted: readable(mix(bg, ink, 0.66)), faint: readable(mix(bg, ink, 0.5)),
    line: mix(bg, ink, 0.14), 'line-subtle': mix(bg, ink, 0.09), 'line-strong': mix(bg, ink, 0.26),
    'diff-add': diffTint(colors.green, 8), 'diff-del': diffTint(colors.red, 8),
    'diff-selected': diffTint(accent, 15),
    hover: raised, accent, 'on-accent': onAccent,
    tint: mix(bg, colors.selectionBackground, 0.32), 'tint-line': mix(bg, accent, 0.42),
    orange: readable(mix(colors.yellow, colors.red, 0.5)),
    cyan: readable(colors.cyan), magenta: readable(colors.magenta),
    good: readable(colors.green), warning: readable(colors.yellow), danger: readable(colors.red),
  }
}

// xterm decorations require opaque RGB values. Keep other hits quieter than
// the active one and choose their text against the actual blended background.
export function terminalSearchColors(colors) {
  const { bg, ink, accent, 'on-accent': activeInk } = terminalChrome(colors)
  const match = mix(bg, accent, 0.40)
  const matchInk = contrastRatio(match, ink) >= 4.5 ? ink : (schemeForBackground(match) === 'dark' ? WHITE : BLACK)
  return { match, matchInk, active: accent, activeInk }
}
