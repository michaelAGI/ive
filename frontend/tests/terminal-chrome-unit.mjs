import assert from 'node:assert/strict'
import { test } from 'node:test'
import { terminalChrome, terminalSearchColors } from '../src/lib/terminalChrome.js'
import { TERMINAL_PROFILES, profileColors } from '../src/lib/terminalProfiles.js'

function contrast(a, b) {
  const lum = hex => hex.slice(1).match(/../g).reduce((sum, pair, i) => {
    const n = parseInt(pair, 16) / 255
    return sum + [0.2126, 0.7152, 0.0722][i] * (n <= 0.04045 ? n / 12.92 : ((n + 0.055) / 1.055) ** 2.4)
  }, 0)
  const [low, high] = [lum(a), lum(b)].sort((x, y) => x - y)
  return (high + 0.05) / (low + 0.05)
}

test('welcome palettes keep terminal text, selected text and colored output readable', () => {
  for (const name of ['Blossom', 'Peach', 'Matcha', 'Lilac', 'Dusk', 'Lagoon']) {
    const colors = profileColors({ name })
    assert.ok(contrast(colors.foreground, colors.selectionBackground) >= 4.5, name + ' selection')
    for (const key of ['foreground', 'cursor', 'red', 'green', 'blue', 'cyan', 'yellow', 'magenta',
      'brightBlack', 'brightRed', 'brightGreen', 'brightBlue', 'brightCyan', 'brightYellow', 'brightMagenta']) {
      assert.ok(contrast(colors.background, colors[key]) >= 4.5, name + ' ' + key)
    }
  }
})

test('text, links, status and buttons stay readable on each profile and on low-contrast custom palettes', () => {
  const profiles = TERMINAL_PROFILES.map(name => profileColors({ name }))
  for (const background of ['#000000', '#747474', '#757575', '#767676', '#777777', '#888888', '#ffffff', '#ee00cc']) {
    profiles.push(Object.fromEntries(Object.keys(profiles[0]).map(key => [key, background])))
  }
  for (const colors of profiles) {
    const t = terminalChrome(colors)
    assert.equal(t.bg, colors.background)
    for (const surface of [t.bg, t.surface, t['surface-2'], t['diff-add'], t['diff-del'], t['diff-selected']]) {
      for (const key of ['ink', 'muted', 'faint', 'accent', 'good', 'warning', 'danger', 'cyan', 'magenta', 'orange']) {
        assert.ok(contrast(surface, t[key]) >= 4.5, key + ' on ' + surface)
      }
    }
    assert.ok(contrast(t.accent, t['on-accent']) >= 4.5)
    const search = terminalSearchColors(colors)
    assert.equal(search.active, t.accent)
    assert.notEqual(search.match, search.active)
    assert.ok(contrast(search.matchInk, search.match) >= 4.5)
    assert.ok(contrast(search.activeInk, search.active) >= 4.5)
  }
})
