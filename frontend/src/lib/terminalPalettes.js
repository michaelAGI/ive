export const ANSI_KEYS = [
  'black', 'red', 'green', 'yellow', 'blue', 'magenta', 'cyan', 'white',
  'brightBlack', 'brightRed', 'brightGreen', 'brightYellow', 'brightBlue', 'brightMagenta', 'brightCyan', 'brightWhite',
]
export const MAIN_COLOR_KEYS = ['background', 'foreground', 'cursor', 'selectionBackground']
export const COLOR_KEYS = [...MAIN_COLOR_KEYS, ...ANSI_KEYS]

// Shared indexed colors for the profiles based on macOS Terminal.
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
  // The accent in the workspace follows the terminal's blue slot.
  Blossom: profile('#fff0f4', '#452333', '#a62359', '#fac8db', [
    '#382434', '#b91d46', '#286342', '#88520d', '#a62359', '#803c8c', '#14616b', '#d2bec6',
    '#795966', '#c02750', '#227044', '#955312', '#b32468', '#8e3d90', '#146975', '#fff9fb',
  ]),
  Peach: profile('#ffe4cd', '#532611', '#a03913', '#ffc49e', [
    '#3c2820', '#ad2028', '#326131', '#704701', '#a03913', '#8e335e', '#125867', '#cebaa7',
    '#745447', '#ad2a38', '#35653e', '#804912', '#ac3d10', '#853174', '#075f64', '#fff8ef',
  ]),
  Novel: profile('#dfdbc3', '#4d2f2d', '#3a2322', '#878563', lightAnsi),
  Matcha: profile('#e8f5e6', '#1d3629', '#1e664b', '#bce2be', [
    '#1d342a', '#a33636', '#2a6036', '#775211', '#1e664b', '#764186', '#125c71', '#bdcfc2',
    '#4c6757', '#b53141', '#296838', '#895015', '#146b52', '#834586', '#07647c', '#f7fff5',
  ]),
  Lilac: profile('#eee6ff', '#432565', '#6b35a9', '#d2bdfb', [
    '#302040', '#ae2841', '#24603d', '#74490e', '#6b35a9', '#96356e', '#165c75', '#cdc3dc',
    '#665777', '#b32950', '#276539', '#854815', '#693fc1', '#9c2a81', '#08637b', '#fcfaff',
  ]),
  Dusk: profile('#282139', '#f5ecff', '#c6a9ff', '#594578', [
    '#473958', '#ff96aa', '#99ddb6', '#ffd19a', '#c6a9ff', '#f6a8dd', '#93dcef', '#e6d9f2',
    '#a193b6', '#ffadc2', '#adf4ce', '#ffe1a6', '#dcc3ff', '#ffc3ec', '#b2e8ff', '#fefaff',
  ]),
  Ocean: profile('#2b66c9', '#ffffff', '#ffffff', '#2986ff', darkAnsi),
  Lagoon: profile('#113c40', '#d5fff9', '#7fe4cf', '#326565', [
    '#1e5150', '#ff9c93', '#b0e698', '#fbd782', '#7fe4cf', '#efaddd', '#90ddff', '#d1f6ee',
    '#91b8b2', '#ffb9b0', '#c8fbb5', '#ffe8af', '#a3f4df', '#ffc8ea', '#b0ebff', '#f4fffe',
  ]),
  Homebrew: profile('#000000', '#28fe14', '#38fe27', '#0c2eee', darkAnsi),
}
export const TERMINAL_PROFILES = Object.keys(PRESETS)
