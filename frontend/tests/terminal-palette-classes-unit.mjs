// A terminal profile recolors the app through CSS variables. Any fixed Tailwind
// palette class without a mapping keeps its own color and can become unreadable
// on a light or saturated profile.
import assert from 'node:assert/strict'
import { readFileSync, readdirSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { test } from 'node:test'

const root = fileURLToPath(new URL('../src/', import.meta.url))
const css = readFileSync(join(root, 'index.css'), 'utf8')
const block = css.match(/html\[data-terminal-profile\]\s*\{([^}]*)\}/)?.[1] ?? ''
const PALETTE = 'slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose'
const CLASS = new RegExp(`\\b(?:bg|text|border|ring|fill|stroke|from|to|via|outline|divide|decoration|caret)-((?:${PALETTE})-\\d{2,3})\\b`, 'g')

function sources(dir) {
  return readdirSync(dir, { withFileTypes: true }).flatMap(entry => {
    const path = join(dir, entry.name)
    if (entry.isDirectory()) return sources(path)
    return /\.(jsx?|tsx?)$/.test(entry.name) ? [path] : []
  })
}

test('every Tailwind palette color used in the app follows the terminal profile', () => {
  assert.ok(block, 'html[data-terminal-profile] block not found in index.css')
  const missing = new Map()
  for (const file of sources(root)) {
    for (const [, color] of readFileSync(file, 'utf8').matchAll(CLASS)) {
      if (!block.includes(`--color-${color}:`)) missing.set(color, file.slice(root.length))
    }
  }
  assert.deepEqual([...missing].map(([color, file]) => `${color} (${file})`), [])
})
