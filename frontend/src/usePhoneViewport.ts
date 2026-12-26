import { useEffect, useState } from 'react'

/** Fit unzoomed content to the visible viewport, including Safari's keyboard. */
export function usePhoneViewport() {
  const [keyboardOpen, setKeyboardOpen] = useState(false)
  useEffect(() => {
    const viewport = window.visualViewport
    let frame = 0
    let baseline = window.innerHeight
    let width = window.innerWidth
    const update = () => {
      cancelAnimationFrame(frame)
      frame = requestAnimationFrame(() => {
        if (Math.abs(window.innerWidth - width) > 120) { width = window.innerWidth; baseline = window.innerHeight }
        baseline = Math.max(baseline, window.innerHeight)
        const focused = document.activeElement instanceof HTMLInputElement || document.activeElement instanceof HTMLTextAreaElement
        const height = viewport && viewport.scale === 1 ? viewport.height : window.innerHeight
        document.documentElement.style.setProperty('--nx-viewport-height', `${height}px`)
        setKeyboardOpen(focused && (window.innerHeight - height > 100 || baseline - height > 140))
      })
    }
    update()
    viewport?.addEventListener('resize', update); window.addEventListener('resize', update)
    document.addEventListener('focusin', update); document.addEventListener('focusout', update)
    return () => { cancelAnimationFrame(frame); viewport?.removeEventListener('resize', update); window.removeEventListener('resize', update); document.removeEventListener('focusin', update); document.removeEventListener('focusout', update); document.documentElement.style.removeProperty('--nx-viewport-height') }
  }, [])
  return keyboardOpen
}
