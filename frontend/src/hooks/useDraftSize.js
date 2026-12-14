import { useLayoutEffect, useRef } from 'react'

// Older system webviews don't support field-sizing. Measure on text changes
// and width changes only, so a wrap after rotating a phone is handled too.
export default function useDraftSize(value, enabled = true) {
  const ref = useRef(null)
  useLayoutEffect(() => {
    const field = ref.current
    if (!field || !enabled || CSS.supports('field-sizing', 'content')) return
    let width
    const resize = () => {
      if (width === field.offsetWidth) return
      width = field.offsetWidth
      field.style.height = 'auto'
      field.style.height = field.scrollHeight + 'px'
    }
    resize()
    const observer = new ResizeObserver(resize)
    observer.observe(field)
    return () => { observer.disconnect(); field.style.height = '' }
  }, [value, enabled])
  return ref
}
