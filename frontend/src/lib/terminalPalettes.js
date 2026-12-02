export const ANSI_KEYS = [
  'black', 'red', 'green', 'yellow', 'blue', 'magenta', 'cyan', 'white',
  'brightBlack', 'brightRed', 'brightGreen', 'brightYellow', 'brightBlue', 'brightMagenta', 'brightCyan', 'brightWhite',
]
export const MAIN_COLOR_KEYS = ['background', 'foreground', 'cursor', 'selectionBackground']
export const COLOR_KEYS = [...MAIN_COLOR_KEYS, ...ANSI_KEYS]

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
export function profile(background, foreground, cursor, selectionBackground, ansi) {
  return { background, foreground, cursor, selectionBackground,
    ...Object.fromEntries(ANSI_KEYS.map((key, index) => [key, ansi[index]])) }
}

export const PRESETS = {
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
