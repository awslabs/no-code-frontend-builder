// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// Build-session state and flow, extracted verbatim from App.tsx: the phase and
// log state of the build screen, the one background-capable build session, and
// the startBuild / resumeBackgroundBuild flows. Cross-cutting App state is
// reached through a lazily-evaluated deps getter so every read happens at
// invocation time with the current render's values — exactly the closure
// semantics the inline functions had.
//
// The build stream is deliberately NOT tracked in App's projectStreamsRef:
// aborting it cancels the build server-side (kills Kiro, deletes the partial
// project). It survives navigation via the session held here.

import { useRef, useState } from 'react'
import type { Dispatch, RefObject, SetStateAction } from 'react'
import { api, errorMessage, readJsonOrEmpty, type ErrorBody } from '@/lib/api'
import { readSseStream } from '@/lib/sse'
import { buildNotification, previewUnavailable, streamWarning } from '@/lib/previewStatus'
import type { AppView, BuildMode, BuildPhase, StreamEvent } from '@/types/api'
import type { BuildSettings } from '@/lib/settings'

// A build the user sent to the background from the "Build in Progress"
// dialog. The stream keeps running and writes into the session; the pill on
// the home screen mirrors its phase. One build at a time.
export type BuildSession = {
  projectId: string | null
  name: string
  background: boolean
  phase: BuildPhase
  logs: string[]
  previewUrl: string | null
  /** Set when the source was saved but the preview server did not come up. */
  previewError: string | null
  controller: AbortController
}

export type BuildSessionDeps = {
  apiUrl: string
  projectName: string
  validateProjectName: (name: string) => string | null
  ensureKiroAuth: () => Promise<boolean>
  buildMode: BuildMode
  specContent: string
  prompt: string
  componentLib: string
  brandColors: { primary: string; secondary: string; accent: string }
  previewTheme: 'dark' | 'light'
  selectedModel: string
  buildSettings: BuildSettings
  selectedDesignSystemId: string
  referenceImages: { description: string; image?: string }[]
  debugMode: boolean
  iframeRef: RefObject<HTMLIFrameElement | null>
  setActiveFiles: Dispatch<SetStateAction<string[]>>
  setDebugLogs: Dispatch<SetStateAction<string[]>>
  setActiveTab: (tab: 'preview') => void
  setArchitectureContent: (content: string | null) => void
  /**
   * Fired once a build reports complete, for work that should warm up before
   * the user asks for it (currently the Documentation document). Must not
   * throw and must not steal focus — a background build's user is elsewhere.
   */
  /**
   * Fired when a build reaches 'complete'. Receives the built project's id
   * explicitly: `deps` is captured once when the build starts, from the naming
   * screen where currentProjectId is still null, so a callback that read the
   * id from its closure would see null minutes later and silently do nothing.
   */
  onBuildComplete?: (projectId: string) => void
  setCurrentProjectId: (id: string | null) => void
  setPreviewUrl: (url: string | null) => void
  /** Show (message) or clear (null) the "source saved, preview unavailable" panel. */
  setPreviewUnavailable: (message: string | null) => void
  setHasConversation: (value: boolean) => void
  setProjectsList: (list: { id: string, name: string, port?: number, mtime?: number }[]) => void
  setProjectName: (name: string) => void
  setEditLogs: (logs: { type: string, content: string }[]) => void
  setAppView: (view: AppView) => void
}

export function useBuildSession(getDeps: () => BuildSessionDeps) {
  const buildSessionRef = useRef<BuildSession | null>(null)
  const [backgroundBuild, setBackgroundBuild] = useState<{ projectId: string | null; name: string; phase: BuildPhase } | null>(null)
  const [buildPhase, setBuildPhase] = useState<BuildPhase>('naming')
  const [buildLogs, setBuildLogs] = useState<string[]>([])

  const startBuild = async () => {
    const deps = getDeps()
    if (!deps.projectName.trim() || deps.validateProjectName(deps.projectName)) return

    const existing = buildSessionRef.current
    if (existing && existing.background && existing.phase !== 'ready' && existing.phase !== 'error') {
      setBuildLogs([`Error: "${existing.name}" is still building in the background. Open it from Home to watch it, or cancel it before starting another build.`])
      setBuildPhase('error')
      return
    }

    // Kiro does the actual build — verify it's signed in before starting,
    // otherwise the stream stalls emitting endless "logging in" lines
    if (!(await deps.ensureKiroAuth())) return

    const requirements = deps.buildMode === 'spec' ? deps.specContent : deps.prompt
    const session: BuildSession = {
      projectId: null,
      name: deps.projectName,
      background: false,
      phase: 'setup',
      logs: [],
      previewUrl: null,
      previewError: null,
      controller: new AbortController(),
    }
    buildSessionRef.current = session
    setBackgroundBuild(null)

    // Session-routed writers: while the build runs in the background these
    // update only the session and the home pill — never the builder UI the
    // user may have replaced by opening another project.
    const log = (line: string) => {
      session.logs.push(line)
      if (!session.background) setBuildLogs(prev => [...prev, line])
    }
    const phase = (p: BuildPhase) => {
      session.phase = p
      if (session.background) setBackgroundBuild({ projectId: session.projectId, name: session.name, phase: p })
      else setBuildPhase(p)
    }

    setBuildPhase('setup')
    setBuildLogs([])
    deps.setActiveFiles([])
    deps.setDebugLogs([])
    deps.setActiveTab('preview')
    deps.setArchitectureContent(null)
    deps.setPreviewUnavailable(null)
    let buildSawTerminal = false

    try {
      const response = await api.build.stream(deps.apiUrl, {
        name: deps.projectName,
        requirements,
        component_lib: deps.componentLib,
        build_scope: 'ui-only',
        brand_colors: deps.brandColors,
        theme_mode: deps.previewTheme,
        model: deps.selectedModel,
        settings: { ...deps.buildSettings, model: deps.selectedModel, design_system: deps.selectedDesignSystemId },
        reference_images: deps.referenceImages.filter(r => r.image).map(r => ({ image: r.image, description: r.description })),
        debug: deps.debugMode
      }, session.controller.signal)

      // A non-SSE error response (e.g. 400 from name validation) has no
      // "data:" lines — without this check the UI would stay on "setup" forever
      if (!response.ok) {
        const err = await readJsonOrEmpty<ErrorBody>(response)
        log(`Error: ${errorMessage(err, `Build failed to start (HTTP ${response.status})`)}`)
        phase('error')
        return
      }

      await readSseStream<StreamEvent>(response, data => {
        if (data.status === 'setup') phase('setup')
        if (data.status === 'starting') phase('starting')
        if (data.type === 'debug' && !session.background) {
          deps.setDebugLogs(prev => [...prev, data.message])
        }
        // Handle step messages - show progress in build logs
        if (data.type === 'step') {
          log(`⚡ ${data.message}`)
          // Also update phase if provided
          if (data.status === 'setup') phase('setup')
          if (data.status === 'starting') phase('starting')
          if (data.status === 'building') phase('building')
        }
        // Both warning shapes: the restart and a failed first install send
        // `status`, older events `type`.
        const warning = streamWarning(data)
        if (warning) log(`⚠️ ${warning}`)
        const unavailable = previewUnavailable(data)
        if (unavailable) {
          session.previewError = unavailable
          log(`⚠️ Source saved, preview unavailable: ${unavailable}`)
        }
        if (data.status === 'preview_ready') {
          // Store URL locally — don't show preview until build completes
          session.previewUrl = data.url
          session.projectId = data.project_id
          if (!session.background) deps.setCurrentProjectId(data.project_id)
          phase('building')
        }
        if (data.status === 'building') phase('building')
        // Handle structured file operations
        if (data.type === 'file_write' || data.type === 'file_edit') {
          if (!session.background) {
            deps.setActiveFiles(prev => {
              const file = data.file.replace(/^.*\//, '') // Get filename only
              if (!prev.includes(file)) return [...prev.slice(-4), file]
              return prev
            })
          }
          log(`📝 ${data.file}`)
        }
        if (data.type === 'file_read') {
          log(`📖 ${data.file}`)
        }
        if (data.type === 'tool_complete') {
          log(data.message)
        }
        if (data.type === 'output') {
          log(data.text)
        }
        if (data.status === 'restarting') {
          log('🔄 Refreshing dev server...')
        }
        if (data.status === 'complete') {
          buildSawTerminal = true
          // The source and v0 are saved either way; without a preview the
          // project opens on the Retry preview panel instead of a dead iframe.
          phase('ready')
          if (!session.background) {
            deps.setPreviewUrl(session.previewError ? null : session.previewUrl)
            deps.setPreviewUnavailable(session.previewError)
            deps.setActiveFiles([])
            deps.setHasConversation(true)  // Build was a conversation with Kiro, so resume context on next message
            // Refresh the preview iframe after a short delay to ensure server is ready
            if (!session.previewError) setTimeout(() => {
              if (deps.iframeRef.current) {
                // Re-assigning the same URL forces the iframe to reload
                const currentSrc = deps.iframeRef.current.src
                deps.iframeRef.current.src = currentSrc
              }
            }, 2000)
          } else {
            // Home screen shows the finished project once the list refreshes
            api.projects.list(deps.apiUrl).then(r => deps.setProjectsList(r.data)).catch(() => {})
          }
          // Show native notification (works even when app is in background).
          // "Your app is ready" only when the preview really is.
          if (window.noCodeFrontendBuilder?.showNotification) {
            const note = buildNotification(session.name, session.previewError)
            window.noCodeFrontendBuilder.showNotification(note.title, note.body)
          }
          // Start the documentation document now, so the tab is instant when
          // the user gets there. The backend declines to re-run Kiro if a
          // document already exists, so this is safe to fire unconditionally;
          // it is deliberately not awaited and its failures are swallowed.
          if (session.projectId) deps.onBuildComplete?.(session.projectId)
        }
        if (data.error) {
          buildSawTerminal = true
          log(`Error: ${data.error}`)
          phase('error')
        }
      })
      // Stream ended without a terminal event (backend died mid-build):
      // surface it instead of animating "Building…" forever.
      if (!buildSawTerminal) {
        log('Error: the build stream ended unexpectedly. The backend may have stopped — check the app and try again.')
        phase('error')
      }
    } catch (error) {
      if ((error as Error)?.name === 'AbortError') return  // user cancelled the build
      log(`Error: ${error}`)
      phase('error')
    }
  }

  const resumeBackgroundBuild = () => {
    const deps = getDeps()
    const session = buildSessionRef.current
    if (!session) { setBackgroundBuild(null); return }
    session.background = false
    setBackgroundBuild(null)
    deps.setProjectName(session.name)
    setBuildLogs([...session.logs])
    deps.setActiveFiles([])
    deps.setEditLogs([])
    deps.setCurrentProjectId(session.projectId)
    deps.setPreviewUrl(session.phase === 'ready' && !session.previewError ? session.previewUrl : null)
    deps.setPreviewUnavailable(session.phase === 'ready' ? session.previewError : null)
    deps.setHasConversation(session.phase === 'ready')
    deps.setActiveTab('preview')
    deps.setAppView('building')
    setBuildPhase(session.phase)
    if (session.phase === 'ready' || session.phase === 'error') buildSessionRef.current = null
  }

  return {
    buildPhase, setBuildPhase,
    buildLogs, setBuildLogs,
    backgroundBuild, setBackgroundBuild,
    buildSessionRef,
    startBuild,
    resumeBackgroundBuild,
  }
}
