import { useCallback, useLayoutEffect, useRef, useState } from 'react'

const EDGE = 2 // fractional layout/physical-pixel rounding

/** Following is reader intent, not a distance measured against newly reflowed
 * content. ResizeObserver covers both viewport and content geometry (composer,
 * panels, fonts, images and async commits) without polling or walking history. */
export default function useReaderFollow() {
  const scrollerRef = useRef<HTMLDivElement>(null)
  const pagesRef = useRef<HTMLDivElement>(null)
  const following = useRef(true)
  const [away, setAway] = useState(false)

  const setFollowing = useCallback((value: boolean) => {
    const el = scrollerRef.current
    if (el) el.dataset.following = String(value)
    if (following.current !== value) {
      following.current = value
      setAway(!value)
    }
  }, [])

  const pause = useCallback(() => setFollowing(false), [setFollowing])
  const pin = useCallback(() => {
    const el = scrollerRef.current
    if (el && following.current) el.scrollTo({ top: el.scrollHeight, behavior: 'instant' })
  }, [])
  const toLatest = useCallback(() => { setFollowing(true); pin() }, [setFollowing, pin])

  useLayoutEffect(() => {
    const el = scrollerRef.current
    const pages = pagesRef.current
    if (!el || !pages) return
    setFollowing(following.current)
    let previousTop = el.scrollTop
    let previousMax = el.scrollHeight - el.clientHeight
    let touchY: number | undefined
    const sample = () => {
      previousTop = el.scrollTop
      previousMax = el.scrollHeight - el.clientHeight
    }
    const onResize = () => { pin(); sample() }
    const onScroll = () => {
      const top = el.scrollTop
      const max = el.scrollHeight - el.clientHeight
      // Do not turn browser clamping/anchoring during a resize into user intent.
      // An upward move within unchanged geometry also covers scrollbar dragging.
      if (Math.abs(previousMax - max) <= EDGE) {
        if (following.current && top < previousTop - EDGE && max - top > EDGE) pause()
        else if (!following.current && top > previousTop && max - top <= EDGE) setFollowing(true)
      }
      sample()
    }
    const onWheel = (event: WheelEvent) => {
      if (!event.ctrlKey && event.deltaY < 0 && !isInnerScroller(event.target) && el.scrollTop > 0) pause()
    }
    const onKey = (event: KeyboardEvent) => {
      if (event.target !== el || event.defaultPrevented || event.altKey || event.metaKey) return
      if (['ArrowUp', 'PageUp', 'Home'].includes(event.key) || (event.key === ' ' && event.shiftKey)) pause()
    }
    const onTouchStart = (event: TouchEvent) => {
      touchY = event.touches.length === 1 && !isInnerScroller(event.target) ? event.touches[0].clientY : undefined
    }
    const onTouchMove = (event: TouchEvent) => {
      if (touchY === undefined || event.touches.length !== 1) return
      if (event.touches[0].clientY > touchY + 6 && el.scrollTop > 0) pause()
    }
    const isInnerScroller = (target: EventTarget | null) => target instanceof Element && Boolean(target.closest('textarea, pre, select'))
    const observer = new ResizeObserver(onResize)
    observer.observe(el)
    observer.observe(pages)
    el.addEventListener('scroll', onScroll, { passive: true })
    el.addEventListener('wheel', onWheel, { passive: true })
    el.addEventListener('keydown', onKey)
    el.addEventListener('touchstart', onTouchStart, { passive: true })
    el.addEventListener('touchmove', onTouchMove, { passive: true })
    onResize()
    return () => {
      observer.disconnect()
      el.removeEventListener('scroll', onScroll)
      el.removeEventListener('wheel', onWheel)
      el.removeEventListener('keydown', onKey)
      el.removeEventListener('touchstart', onTouchStart)
      el.removeEventListener('touchmove', onTouchMove)
    }
  }, [pin, pause, setFollowing])

  return { scrollerRef, pagesRef, away, pause, toLatest }
}
