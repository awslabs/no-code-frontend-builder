// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useLayoutEffect, useRef, useState, type CSSProperties } from 'react'

/**
 * Keeps an absolutely positioned popover inside its bounds element (the
 * closest `[data-panel-bounds]` ancestor, else the window).
 *
 * The Tools panels open under the Tools button and were sized to the window
 * (`100vw`), so in the builder their right side ran under the chat column.
 * This caps the width at the bounds' width minus `margin` on each side and,
 * when the panel would still overflow on the right, shifts it left.
 */
export function useFitToBounds<T extends HTMLElement>(maxWidth: number, margin = 16) {
  const ref = useRef<T>(null)
  const [style, setStyle] = useState<CSSProperties>({ width: maxWidth })

  useLayoutEffect(() => {
    const el = ref.current
    const anchor = el?.offsetParent
    if (!el || !anchor) return
    const bounds = el.closest('[data-panel-bounds]')
    const fit = () => {
      const b = bounds?.getBoundingClientRect() ?? { left: 0, right: window.innerWidth }
      const anchorLeft = anchor.getBoundingClientRect().left
      const width = Math.max(0, Math.min(maxWidth, b.right - b.left - 2 * margin))
      // Offset from the anchor: 0 when it fits, negative to pull it left,
      // never past the left edge of the bounds.
      const overflow = anchorLeft + width - (b.right - margin)
      const left = overflow > 0 ? Math.max(b.left + margin - anchorLeft, -overflow) : 0
      setStyle(prev => (prev.width === width && prev.left === left ? prev : { width, left }))
    }
    fit()
    const observer = new ResizeObserver(fit)
    if (bounds) observer.observe(bounds)
    window.addEventListener('resize', fit)
    return () => { observer.disconnect(); window.removeEventListener('resize', fit) }
  }, [maxWidth, margin])

  return { ref, style }
}
