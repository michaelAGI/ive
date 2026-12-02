// Test page for tests/live-profile-colors.mjs: the real Mermaid block, the real
// whiteboard and the real floating-controls styles under the real theme runtime.
import { useState } from 'react'
import { createRoot } from 'react-dom/client'
import '../../src/index.css'
import { initTheme } from '../../src/lib/theme.js'
import { profileColors, selectTerminalProfile, setTerminalColor } from '../../src/lib/terminalProfiles.js'
import { styleFloatingControls } from '../../src/lib/floatingControls.js'
import MermaidBlock from '../../src/components/session/MermaidBlock.jsx'
import ExcalidrawWrapper from '../../src/components/board/ExcalidrawWrapper.jsx'

initTheme()

// Picture-in-Picture is a separate document; a same-origin frame is one too
// and inherits nothing from the app either.
function openFloating() {
  const frame = document.createElement('iframe')
  frame.id = 'floating'
  frame.style.cssText = 'width:260px;height:88px;border:0'
  document.body.append(frame)
  const doc = frame.contentDocument
  styleFloatingControls(doc)
  doc.body.innerHTML = '<div class="row"><button class="rec" id="pip-rec">● Record</button><button class="shot" id="pip-shot">◉ Capture</button></div>'
}

window.iveHarness = {
  openFloating,
  profile: (name) => selectTerminalProfile(name),
  customFrom: (name) => selectTerminalProfile('custom', profileColors({ name, custom: null })),
  setColor: setTerminalColor,
}

let saved = { elements: [
  { type: 'rect', x: 20, y: 20, w: 60, h: 40, color: '#6366f1', strokeWidth: 4 },
  { type: 'path', points: [{ x: 100, y: 90 }, { x: 300, y: 90 }], color: '#e4e4e7', strokeWidth: 6 },
] }
function Board() {
  const [revision, setRevision] = useState(0)
  window.iveHarness.saved = () => saved
  window.iveHarness.reopenBoard = () => setRevision(v => v + 1)
  return <ExcalidrawWrapper key={revision} initialData={saved} onChange={data => { saved = data }} taskId="t" />
}
createRoot(document.getElementById('root')).render(
  <div style={{ display: 'grid', gap: 12, padding: 12 }}>
    <div id="mermaid"><MermaidBlock code={'graph TD\n  A[Start] --> B[Ziel]'} /></div>
    <div id="board" style={{ width: 480, height: 320 }}>
      <Board />
    </div>
  </div>,
)
