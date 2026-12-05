// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// Version history state and flows, extracted verbatim from App.tsx: the
// versions list, the read-only version preview (a second dev server on the
// snapshot copy, surfaced by the amber banner), and the non-destructive
// rewind. Cross-cutting App state is reached through a lazily-evaluated deps
// getter so every read happens at invocation time with the current render's
// values — exactly the closure semantics the inline functions had.

import { useRef, useState } from 'react'
import { api, errorMessage } from '@/lib/api'
import { readSseStream } from '@/lib/sse'
import { previewUnavailable, PREVIEW_UNAVAILABLE_TITLE, streamWarning } from '@/lib/previewStatus'
import type { StreamEvent, Version } from '@/types/api'

export type VersionsDeps = {
  apiUrl: string
  currentProjectId: string | null
  projectStreamSignal: () => AbortController
  projectStreamsRef: { current: Set<AbortController> }
  setEditLogs: (updater: (prev: {type: string, content: string}[]) => {type: string, content: string}[]) => void
  setInspectorActive: (active: boolean) => void
  setInspectorElement: (element: null) => void
  setInlineEditing: (editing: boolean) => void
  editLoading: boolean
  refreshPreview: () => void
  /** Why the preview is down when the "source saved, preview unavailable" panel shows; otherwise null. */
  previewUnavailable: string | null
  /** Show (message) or clear (null) the "source saved, preview unavailable" panel. */
  setPreviewUnavailable: (message: string | null) => void
  isAbort: (error: unknown) => boolean
  /** Bring the chat log into view: rewind reports its progress there. */
  showChat: () => void
}

export function useVersions(getDeps: () => VersionsDeps) {
  const [versions, setVersions] = useState<Version[]>([])
  const [currentVersion, setCurrentVersion] = useState<number | null>(null)
  const [historyBytes, setHistoryBytes] = useState(0)
  const [rewindingTo, setRewindingTo] = useState<string | null>(null)
  // Read-only preview of an earlier version: a second dev server on the snapshot copy.
  const [versionPreview, setVersionPreview] = useState<{ timestamp: string; version: number; url: string } | null>(null)
  const [versionPreviewLoading, setVersionPreviewLoading] = useState<string | null>(null)

  // The project the listed versions were loaded for. A failed refresh (an
  // error response or a failed request) keeps the list it already shows for
  // that project: the header badge, Export deck and Capture read it, and
  // every save now refreshes it. Only a list loaded for another project is
  // cleared.
  const listedProjectRef = useRef<string | null>(null)
  const clearIfListedForAnotherProject = (projectId: string) => {
    if (listedProjectRef.current === projectId) return
    setVersions([])
    listedProjectRef.current = null
  }

  const fetchHistory = async () => {
    const deps = getDeps()
    const projectId = deps.currentProjectId
    if (!projectId) return
    const controller = deps.projectStreamSignal()
    try {
      const { ok, data } = await api.versions.list(deps.apiUrl, projectId, controller.signal)
      if (controller.signal.aborted) return
      if (!ok) { clearIfListedForAnotherProject(projectId); return }
      setVersions(data.versions || [])
      setCurrentVersion(data.current_version ?? null)
      setHistoryBytes(data.history_bytes || 0)
      listedProjectRef.current = projectId
    } catch {
      if (!controller.signal.aborted) clearIfListedForAnotherProject(projectId)
    } finally {
      deps.projectStreamsRef.current.delete(controller)
    }
  }

  const stopVersionPreview = async () => {
    const deps = getDeps()
    const active = versionPreview
    if (!active) return
    setVersionPreview(null)
    if (!deps.currentProjectId) return
    try {
      await api.versions.stopPreview(deps.apiUrl, deps.currentProjectId, active.timestamp)
    } catch { /* the backend also stops it with the project */ }
  }

  const previewVersion = async (target: Version) => {
    const deps = getDeps()
    if (!deps.currentProjectId || versionPreviewLoading || rewindingTo) return
    if (versionPreview?.timestamp === target.timestamp) { await stopVersionPreview(); return }
    const controller = deps.projectStreamSignal()
    setVersionPreviewLoading(target.timestamp)
    try {
      const response = await api.versions.startPreview(deps.apiUrl, deps.currentProjectId, target.timestamp, controller.signal)
      const data = response.data
      if (controller.signal.aborted) return
      if (!response.ok || !data.url) {
        deps.setEditLogs(prev => [...prev, {type: 'error', content: errorMessage(data, `Could not preview v${target.version}`)}])
        return
      }
      setVersionPreview({ timestamp: target.timestamp, version: target.version, url: data.url })
      deps.setInspectorActive(false)
      deps.setInspectorElement(null)
      deps.setInlineEditing(false)
    } catch (error) {
      if (!controller.signal.aborted) deps.setEditLogs(prev => [...prev, {type: 'error', content: `Could not preview v${target.version}: ${error}`}])
    } finally {
      deps.projectStreamsRef.current.delete(controller)
      if (!controller.signal.aborted) setVersionPreviewLoading(null)
    }
  }

  // Rewind is non-destructive: the target's content becomes a new version.
  // The backend streams progress because it also restarts the dev server.
  const rewindToVersion = async (target: Version) => {
    const deps = getDeps()
    if (!deps.currentProjectId || rewindingTo || deps.editLoading) return
    await stopVersionPreview()
    setRewindingTo(target.timestamp)
    // Progress and the result are written to the chat log; make sure it is on screen.
    deps.showChat()
    deps.setEditLogs(prev => [...prev, {type: 'user', content: `Rewind to v${target.version}`}])
    try {
      const response = await api.versions.restoreStream(deps.apiUrl, deps.currentProjectId, target.timestamp, deps.projectStreamSignal().signal)
      // As in chat: a preview that was already down is not restarted by the
      // rewind, so there is nothing to refresh.
      let previewError: string | null = deps.previewUnavailable
      await readSseStream<StreamEvent>(response, data => {
        if (data.status === 'version' && data.version) {
          const version = data.version
          setCurrentVersion(version.version)
          deps.setEditLogs(prev => [...prev, {type: 'complete', content: `✓ v${version.version} · Rewind to v${target.version}`}])
        }
        if (data.status === 'restarting') {
          deps.setEditLogs(prev => [...prev, {type: 'detail', content: '🔄 Refreshing dev server...'}])
        }
        const warning = streamWarning(data)
        if (warning) deps.setEditLogs(prev => [...prev, {type: 'error', content: `⚠ ${warning}`}])
        const unavailable = previewUnavailable(data)
        if (unavailable) {
          previewError = unavailable
          deps.setPreviewUnavailable(unavailable)
          deps.setEditLogs(prev => [...prev, {type: 'error', content: `⚠ ${PREVIEW_UNAVAILABLE_TITLE}: ${unavailable}`}])
        }
        if (data.status === 'complete' && !previewError) {
          setTimeout(deps.refreshPreview, 1000)
        }
        if (data.error) deps.setEditLogs(prev => [...prev, {type: 'error', content: data.error}])
      })
      fetchHistory()
    } catch (error) {
      if (!deps.isAbort(error)) deps.setEditLogs(prev => [...prev, {type: 'error', content: `Rewind failed: ${error}`}])
    } finally {
      setRewindingTo(null)
    }
  }

  return {
    versions, setVersions,
    currentVersion, setCurrentVersion,
    historyBytes,
    rewindingTo,
    versionPreview, setVersionPreview,
    versionPreviewLoading, setVersionPreviewLoading,
    fetchHistory,
    stopVersionPreview,
    previewVersion,
    rewindToVersion,
  }
}
