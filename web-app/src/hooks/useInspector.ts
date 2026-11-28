// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// Inspector state and flows, extracted verbatim from App.tsx: element
// selection state, the deterministic inline text edit (applied to source with
// no Kiro run), "Edit in Data", and the enable/disable handshake with the
// preview. Deps are passed as a plain per-render object: toggleInspector's
// useCallback and the phase-teardown effect need current values for their
// dependency arrays, and the plain functions are recreated each render — the
// same closure semantics the inline declarations had.
//
// beginInlineTextEdit stays in App: it posts through usePreviewBridge's
// postToPreview, which is created after this hook runs.

import { useCallback, useEffect, useState } from 'react'
import type { RefObject } from 'react'
import type { InspectorElement } from '@/components/InspectorOverlay'
import { api, errorMessage } from '@/lib/api'
import type { BuildPhase } from '@/types/api'

export type InspectorDeps = {
  apiUrl: string
  activePreviewUrl: string | null
  versionPreview: { timestamp: string; version: number; url: string } | null
  currentProjectId: string | null
  historyOpen: boolean
  buildPhase: BuildPhase
  iframeRef: RefObject<HTMLIFrameElement | null>
  projectStreamSignal: () => AbortController
  projectStreamsRef: { current: Set<AbortController> }
  setEditLogs: (updater: (prev: {type: string, content: string}[]) => {type: string, content: string}[]) => void
  setCurrentVersion: (version: number | null) => void
  fetchHistory: () => void
  setToolsMenu: (menu: 'data') => void
}

export function useInspector(deps: InspectorDeps) {
  // Inspector state
  const [inspectorActive, setInspectorActive] = useState(false)
  const [inspectorElement, setInspectorElement] = useState<InspectorElement | null>(null)
  const [inlineEditing, setInlineEditing] = useState(false)
  const [dataInitialFile, setDataInitialFile] = useState<string | null>(null)

  // Inline text edit: the preview reports the new text; we apply it to source
  // deterministically (no Kiro) and cut/coalesce an `edit` version.
  const rejectSourceTextEdit = (message: string) => {
    setInlineEditing(false)
    deps.setEditLogs(prev => [...prev, {type: 'error', content: `Text edit failed: ${message}`}])
    const frame = deps.iframeRef.current
    if (frame) { const url = frame.src; frame.src = url }
  }

  const applySourceTextEdit = async (loc: string, kind: 'children' | 'placeholder', oldText: string, newText: string) => {
    setInlineEditing(false)
    if (!deps.currentProjectId || deps.versionPreview) return
    const controller = deps.projectStreamSignal()
    const file = loc.split(':')[0]
    try {
      const r = await api.source.editText(deps.apiUrl, deps.currentProjectId, { loc, kind, old: oldText, new: newText }, controller.signal)
      const d = r.data
      if (controller.signal.aborted) return
      if (!r.ok) {
        rejectSourceTextEdit(errorMessage(d, r.statusText))
        return
      }
      if (d.status === 'ok' && d.version) {
        const version = d.version
        deps.setCurrentVersion(version.version)
        deps.setEditLogs(prev => [...prev, {type: 'complete', content: `✓ v${version.version} · Edited text in ${file}`}])
        if (deps.historyOpen) deps.fetchHistory()
      }
    } catch (e) {
      if (!controller.signal.aborted) rejectSourceTextEdit(String(e))
    } finally {
      deps.projectStreamsRef.current.delete(controller)
    }
  }

  // "Edit in Data": find the data/*.json file that holds this exact string and open it.
  const openTextInData = async (text: string) => {
    if (!deps.currentProjectId) return
    const controller = deps.projectStreamSignal()
    try {
      const r = await api.mockData.find(deps.apiUrl, deps.currentProjectId, text, controller.signal)
      const d = r.data
      if (controller.signal.aborted) return
      if (r.ok && d.file) {
        setDataInitialFile(d.file)
        setInspectorElement(null)
        deps.setToolsMenu('data')
        return
      }
      deps.setEditLogs(prev => [...prev, {type: 'error', content: `"${text.slice(0, 40)}" was not found in data/ — describe the change in chat instead.`}])
    } catch (e) {
      if (!controller.signal.aborted) deps.setEditLogs(prev => [...prev, {type: 'error', content: String(e)}])
    } finally {
      deps.projectStreamsRef.current.delete(controller)
    }
  }

  // Inspector: send enable/disable to iframe
  const toggleInspector = useCallback((on: boolean) => {
    if (on && deps.versionPreview) return
    setInspectorActive(on)
    setInspectorElement(null)
    if (deps.iframeRef.current?.contentWindow && deps.activePreviewUrl) {
      deps.iframeRef.current.contentWindow.postMessage(
        { type: on ? 'ncfb:enable' : 'ncfb:disable' },
        new URL(deps.activePreviewUrl).origin
      )
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [deps.activePreviewUrl, deps.versionPreview])

  // Turn off inspector when navigating away from the ready phase
  useEffect(() => {
    if (deps.buildPhase !== 'ready') {
      setInspectorActive(false)
      setInspectorElement(null)
    }
  }, [deps.buildPhase])

  return {
    inspectorActive, setInspectorActive,
    inspectorElement, setInspectorElement,
    inlineEditing, setInlineEditing,
    dataInitialFile, setDataInitialFile,
    rejectSourceTextEdit,
    applySourceTextEdit,
    openTextInData,
    toggleInspector,
  }
}
