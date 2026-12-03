import assert from 'node:assert/strict'
import { test } from 'node:test'
import { toHex, startupPalette } from '../src/lib/startupColors.js'

test('colors reach the native startup screen only as plain #rrggbb', () => {
  assert.equal(toHex(' #FFFFFF '), '#ffffff')
  assert.equal(toHex('#abc'), '#aabbcc')
  assert.equal(toHex('rgb(33, 39, 52)'), '#212734')
  assert.equal(toHex('rgb(33 39 52 / 50%)'), '#212734')
  for (const bad of ['', 'red', 'color-mix(in srgb, red, blue)', '#12345', 'var(--x-bg)']) assert.equal(toHex(bad), null, bad)
})

test('a palette needs all five tokens and resolves the scheme', () => {
  const tokens = { '--x-bg': '#212734', '--x-ink': '#E6E6E6', '--x-muted': '#9aa3b5', '--x-faint': '#6c7489', '--x-accent': 'rgb(137, 180, 250)' }
  const style = { getPropertyValue: (key) => tokens[key] || '' }
  assert.deepEqual(startupPalette(style, 'dark'), { bg: '#212734', ink: '#e6e6e6', muted: '#9aa3b5', faint: '#6c7489', accent: '#89b4fa', scheme: 'dark' })
  assert.equal(startupPalette(style, 'anything').scheme, 'light')
  delete tokens['--x-faint']
  assert.equal(startupPalette(style, 'dark'), null)
})
