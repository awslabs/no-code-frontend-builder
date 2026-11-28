// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// The iframe postMessage bridge, extracted verbatim from App.tsx: the three
// window "message" listeners (inspector events, a11y/theme/route reports,
// runtime errors), the load-time subscriptions (onPreviewLoad), and the
// preview theme override. Every inbound message is gated by
// isPreviewMessageSource + parsePreviewMessage; outbound messages go
// to a specific iframe with the preview origin as target.
//
// Deps are passed as a plain per-render object (not a lazy getter): the
// effects need the current values for their dependency arrays, and the
// handlers capture the object from the render the effect last ran in —
// exactly what the former inline closures did with the same (deliberately
// truncated, eslint-disabled) dependency arrays.

import { useEffect, useState } from 'react'
import type { RefObject } from 'react'
import { isPreviewMessageSource, MAX_INLINE_TEXT_LENGTH, parsePreviewMessage } from '@/lib/previewMessages'
import type { InlineEditSession } from '@/lib/previewMessages'
import type { InspectorElement } from '@/components/InspectorOverlay'

export type RuntimeError = { kind: string; message: string; stack: string; source: string; line: number | null; col: number | null; time: number; route?: string }

export type PreviewBridgeDeps = {
  activePreviewUrl: string | null
  iframeRef: RefObject<HTMLIFrameElement | null>
  inspectorActive: boolean
  versionPreview: { timestamp: string; version: number; url: string } | null
  currentProjectId: string | null
  historyOpen: boolean
  setInspectorElement: (element: InspectorElement | null) => void
  applySourceTextEdit: (loc: string, kind: 'children', oldText: string, newText: string) => void
  rejectSourceTextEdit: (message: string) => void
  setInlineEditing: (editing: boolean) => void
  inlineEditSession: InlineEditSession
  setEditLogs: (updater: (prev: {type: string, content: string}[]) => {type: string, content: string}[]) => void
  toggleInspector: (on: boolean) => void
  setA11yScanning: (scanning: boolean) => void
  setA11yPath: (path: string | null) => void
  setA11yScore: (score: number | null) => void
  setA11yViolations: (violations: { id: string; impact: string; description: string; help: string; nodes: number; targets: string[] }[]) => void
  setA11yError: (error: string | null) => void
  a11yRescanTimer: { current: number | null }
  requestA11yScan: () => void
  clearPreviewTimers: () => void
  previewLoadTimer: { current: number | null }
}

export function usePreviewBridge(deps: PreviewBridgeDeps) {
  // Preview-only dark/light override. It does not touch project settings.
  const [themeOverride, setThemeOverride] = useState<'light' | 'dark' | null>(null)
  // Set when the preview reports that flipping the scheme changed nothing on
  // the page: the app has no styles for the other scheme (a preview payload,
  // rendered as fixed text only).
  const [themeUnsupported, setThemeUnsupported] = useState<'light' | 'dark' | null>(null)
  // Runtime error capture state
  const [runtimeErrors, setRuntimeErrors] = useState<RuntimeError[]>([])
  // The scheme the preview is actually showing, as reported by the inspector
  // plugin (on subscribe, then on every flip). null until it reports — an
  // older plugin, or a page without one. This, not the project's theme_mode
  // setting, is what screenshots should match: a project set to "dark" whose
  // index.html loads light shows light in the preview.
  const [previewScheme, setPreviewScheme] = useState<'light' | 'dark' | null>(null)

  // Inspector: listen for postMessage from the preview iframe
  useEffect(() => {
    if (!deps.inspectorActive || deps.versionPreview) return

    const handler = (e: MessageEvent<unknown>) => {
      if (!isPreviewMessageSource(e, deps.activePreviewUrl, deps.iframeRef.current?.contentWindow)) return
      const data = parsePreviewMessage(e.data)
      if (!data) return

      if (data.type === 'ncfb:element-selected') {
        deps.setInspectorElement(data)
      }
      if (data.type === 'ncfb:text-edited' && !deps.versionPreview) {
        // Apply only a reply that correlates with the edit the user started
        // (same loc, same nonce, not yet consumed). Anything else is a script
        // in the preview trying to drive a source write through us.
        if (deps.inlineEditSession.consume(data)) {
          deps.applySourceTextEdit(data.loc, 'children', data.old, data.new)
        }
      }
      if (data.type === 'ncfb:text-edit-rejected' && !deps.versionPreview) {
        if (deps.inlineEditSession.pending()) {
          deps.inlineEditSession.clear()
          deps.rejectSourceTextEdit(`Text exceeds the ${MAX_INLINE_TEXT_LENGTH.toLocaleString('en-US')}-character inline-edit limit.`)
        }
      }
      if (data.type === 'ncfb:text-edit-cancelled') {
        deps.inlineEditSession.clear()
        deps.setInlineEditing(false)
        if (data.reason === 'not-editable') {
          deps.setEditLogs(prev => [...prev, {type: 'error', content: 'That text can\'t be edited in place — describe the change instead.'}])
        }
      }
      if (data.type === 'ncfb:request-disable') {
        deps.toggleInspector(false)
      }
    }

    window.addEventListener('message', handler)
    return () => window.removeEventListener('message', handler)
    // Event callbacks use the current project and history state.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [deps.inspectorActive, deps.activePreviewUrl, deps.currentProjectId, deps.historyOpen, deps.versionPreview])

  // A11y: listen for results from the preview iframe
  useEffect(() => {
    const scheduleA11yRescan = () => {
      if (deps.a11yRescanTimer.current) window.clearTimeout(deps.a11yRescanTimer.current)
      deps.a11yRescanTimer.current = window.setTimeout(() => deps.requestA11yScan(), 700)
    }
    const handler = (e: MessageEvent<unknown>) => {
      if (!isPreviewMessageSource(e, deps.activePreviewUrl, deps.iframeRef.current?.contentWindow)) return
      const data = parsePreviewMessage(e.data)
      if (!data) return

      if (data.type === 'ncfb:a11y-results') {
        deps.setA11yScanning(false)
        deps.setA11yPath(data.path)
        deps.setA11yScore(data.score)
        deps.setA11yViolations(data.violations)
        deps.setA11yError(data.error)
      }
      if (data.type === 'ncfb:theme-applied') {
        setThemeUnsupported(data.mode && !data.changed ? data.mode : null)
      }
      // The preview reports client-side navigations (subscribed in
      // onPreviewLoad) and colour-scheme flips (the plugin observes the
      // <html> class, so the app's own toggle and our override both count).
      // Contrast is the commonest finding and is theme-dependent, so either
      // event re-scores the page once it has settled.
      if (data.type === 'ncfb:theme-changed') setPreviewScheme(data.dark ? 'dark' : 'light')
      if (data.type === 'ncfb:route-changed' || data.type === 'ncfb:theme-changed') {
        scheduleA11yRescan()
      }
    }
    window.addEventListener('message', handler)
    return () => {
      window.removeEventListener('message', handler)
      deps.clearPreviewTimers()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [deps.activePreviewUrl, deps.currentProjectId])

  // Runtime errors: subscribe to the preview's error reporter and collect what it sends.
  // Payloads are untrusted text from the preview — rendered as text only.
  const subscribeRuntimeErrors = () => {
    if (deps.iframeRef.current?.contentWindow && deps.activePreviewUrl) {
      const origin = new URL(deps.activePreviewUrl).origin
      deps.iframeRef.current.contentWindow.postMessage({ type: 'ncfb:errors-subscribe' }, origin)
    }
  }

  useEffect(() => {
    const handler = (e: MessageEvent<unknown>) => {
      if (!isPreviewMessageSource(e, deps.activePreviewUrl, deps.iframeRef.current?.contentWindow)) return
      const entry = parsePreviewMessage(e.data)
      if (entry?.type !== 'ncfb:runtime-error') return
      setRuntimeErrors(prev => [...prev.slice(-49), entry])
    }
    window.addEventListener('message', handler)
    return () => window.removeEventListener('message', handler)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [deps.activePreviewUrl])

  // Preview controls (theme override, navigation mirror). Messages go to a
  // specific iframe with the preview origin as target; the plugin only accepts
  // them from window.parent.
  const postToPreview = (frame: HTMLIFrameElement | null, msg: Record<string, unknown>) => {
    if (!frame?.contentWindow || !deps.activePreviewUrl) return
    try { frame.contentWindow.postMessage(msg, new URL(deps.activePreviewUrl).origin) } catch { /* invalid url */ }
  }
  const applyThemeOverride = (mode: 'light' | 'dark' | null, frame: HTMLIFrameElement | null) => {
    postToPreview(frame, { type: 'ncfb:set-theme', mode })
  }
  const toggleThemeOverride = () => {
    const next: 'light' | 'dark' | null = themeOverride === null ? 'dark' : themeOverride === 'dark' ? 'light' : null
    setThemeOverride(next)
    setThemeUnsupported(null)
    applyThemeOverride(next, deps.iframeRef.current)
  }

  // Every preview (re)load starts a clean error list and re-subscribes; errors
  // that fired before the subscription are buffered by the plugin and flushed.
  const onPreviewLoad = () => {
    deps.clearPreviewTimers()
    setRuntimeErrors([])
    // A reload may come up in a different scheme; the subscription below
    // makes the plugin report the new one.
    setPreviewScheme(null)
    deps.setA11yScore(null)
    deps.setA11yViolations([])
    deps.setA11yError(null)
    deps.setA11yPath(null)
    subscribeRuntimeErrors()
    if (themeOverride) applyThemeOverride(themeOverride, deps.iframeRef.current)
    // Ask the preview to report client-side route changes (drives a11y rescans)
    if (deps.iframeRef.current?.contentWindow && deps.activePreviewUrl) {
      deps.iframeRef.current.contentWindow.postMessage({ type: 'ncfb:subscribe-routes' }, new URL(deps.activePreviewUrl).origin)
    }
    deps.previewLoadTimer.current = window.setTimeout(deps.requestA11yScan, 1500)
  }

  return {
    themeOverride,
    previewScheme,
    themeUnsupported, setThemeUnsupported,
    runtimeErrors, setRuntimeErrors,
    postToPreview,
    toggleThemeOverride,
    onPreviewLoad,
  }
}
