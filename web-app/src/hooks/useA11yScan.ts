// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// Accessibility scan state, extracted verbatim from App.tsx: the axe-core
// score/violations reported by the preview plugin, the scan request into the
// iframe, the shared preview timers, and the "Fix with Kiro" composer
// prefill. Deps are passed as a plain per-render object; the functions are
// recreated each render capturing that render's values — the same closure
// semantics the inline declarations had (consumers such as the preview
// bridge's effects capture the instance from the render they last ran in).

import { useCallback, useRef, useState } from 'react'
import type { RefObject } from 'react'

export type A11yScanDeps = {
  activePreviewUrl: string | null
  iframeRef: RefObject<HTMLIFrameElement | null>
  setEditInput: (updater: (prev: string) => string) => void
  editInputRef: RefObject<HTMLTextAreaElement | null>
}

export function useA11yScan(deps: A11yScanDeps) {
  // A11y score state
  const [a11yScore, setA11yScore] = useState<number | null>(null)
  const [a11yViolations, setA11yViolations] = useState<{ id: string; impact: string; description: string; help: string; nodes: number; targets: string[] }[]>([])
  const [a11yPanelOpen, setA11yPanelOpen] = useState(false)
  const [a11yScanning, setA11yScanning] = useState(false)
  const [a11yError, setA11yError] = useState<string | null>(null)
  const [a11yPath, setA11yPath] = useState<string | null>(null)
  const a11yRescanTimer = useRef<number | null>(null)
  const a11yScanTimeout = useRef<number | null>(null)
  const previewLoadTimer = useRef<number | null>(null)
  const clearPreviewTimers = useCallback(() => {
    for (const timer of [a11yRescanTimer, a11yScanTimeout, previewLoadTimer]) {
      if (timer.current !== null) window.clearTimeout(timer.current)
      timer.current = null
    }
  }, [])

  const requestA11yScan = () => {
    if (deps.iframeRef.current?.contentWindow && deps.activePreviewUrl) {
      const origin = new URL(deps.activePreviewUrl).origin
      setA11yScanning(true)
      setA11yError(null)
      deps.iframeRef.current.contentWindow.postMessage({ type: 'ncfb:run-a11y' }, origin)
      // The plugin answers within a few seconds; never leave the spinner stuck.
      if (a11yScanTimeout.current !== null) window.clearTimeout(a11yScanTimeout.current)
      a11yScanTimeout.current = window.setTimeout(() => setA11yScanning(false), 10000)
    }
  }

  const fixA11yWithKiro = () => {
    const lines = a11yViolations.slice(0, 8).map(v =>
      `- ${v.id} (${v.impact}, ${v.nodes} element${v.nodes === 1 ? '' : 's'}): ${v.help}${v.targets[0] ? ` — e.g. ${v.targets[0]}` : ''}`)
    const block = `Fix these accessibility issues${a11yPath ? ` on ${a11yPath}` : ''} reported by axe-core, keeping the current design:\n${lines.join('\n')}`
    deps.setEditInput(prev => prev ? prev + '\n\n' + block : block)
    setA11yPanelOpen(false)
    deps.editInputRef.current?.focus()
  }

  return {
    a11yScore, setA11yScore,
    a11yViolations, setA11yViolations,
    a11yPanelOpen, setA11yPanelOpen,
    a11yScanning, setA11yScanning,
    a11yError, setA11yError,
    a11yPath, setA11yPath,
    a11yRescanTimer,
    previewLoadTimer,
    clearPreviewTimers,
    requestA11yScan,
    fixA11yWithKiro,
  }
}
