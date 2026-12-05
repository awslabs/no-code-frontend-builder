// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// Chat composer state and flows, extracted verbatim from App.tsx: the Build
// and Ask composers (editInput/composerMode), the chat log, the attachment
// chips (screenshot + inspector elements), and the sendEditMessage /
// sendAskMessage / makeThisChange flows. Cross-cutting App state is reached
// through a lazily-evaluated deps getter so every read happens at invocation
// time with the current render's values — exactly the closure semantics the
// inline functions had.
//
// Both streams register with App's projectStreamsRef (via projectStreamSignal)
// so leaving the project aborts them — unlike the build stream, which must
// survive navigation.

import { useRef, useState } from 'react'
import type { Dispatch, SetStateAction } from 'react'
import { api, errorMessage, readJsonOrEmpty, type ErrorBody } from '@/lib/api'
import { readSseStream } from '@/lib/sse'
import { previewUnavailable, PREVIEW_UNAVAILABLE_TITLE, streamWarning } from '@/lib/previewStatus'
import type { StreamEvent } from '@/types/api'

// Shown when a Build-mode run changed no project files (a question, or a run
// that failed before writing): the backend saved no version for it.
const NO_CHANGES_MESSAGE = 'No changes, nothing saved'

export type ChatStreamDeps = {
  apiUrl: string
  currentProjectId: string | null
  ensureKiroAuth: () => Promise<boolean>
  stopVersionPreview: () => Promise<void>
  hasConversation: boolean
  setHasConversation: (value: boolean) => void
  setActiveFiles: Dispatch<SetStateAction<string[]>>
  setCurrentVersion: (version: number | null) => void
  fetchHistory: () => void
  refreshPreview: () => void
  /** Why the preview is down when the "source saved, preview unavailable" panel shows; otherwise null. */
  previewUnavailable: string | null
  /** Show (message) or clear (null) the "source saved, preview unavailable" panel. */
  setPreviewUnavailable: (message: string | null) => void
  projectStreamSignal: () => AbortController
  isAbort: (error: unknown) => boolean
}

export function useChatStream(getDeps: () => ChatStreamDeps) {
  const [editInput, setEditInput] = useState('')
  const [editLogs, setEditLogs] = useState<{type: string, content: string}[]>([])
  const [editLoading, setEditLoading] = useState(false)
  // Composer mode: Build sends a Kiro edit; Ask runs Kiro read-only and never changes files. Sticky for the session.
  const [composerMode, setComposerMode] = useState<'build' | 'ask'>('build')
  // "New thread" arms the next Build message to start a fresh Kiro
  // conversation; it disarms once that message is sent (or on Keep context).
  const [freshThread, setFreshThread] = useState(false)
  const [attachedScreenshot, setAttachedScreenshot] = useState<{filename: string, dataUrl: string} | null>(null)
  // Element contexts from the inspector, sent ahead of the message. Kept out of
  // the textarea so a 3-line source excerpt does not swallow the composer.
  const [attachedElements, setAttachedElements] = useState<{ id: number; label: string; context: string }[]>([])
  const editInputRef = useRef<HTMLTextAreaElement>(null)

  const sendEditMessage = async (forceNewThread: boolean = false) => {
    const deps = getDeps()
    if (!editInput.trim() || editLoading || !deps.currentProjectId) return
    const newThread = forceNewThread || freshThread

    if (!(await deps.ensureKiroAuth())) return

    const elementContexts = attachedElements.map(a => a.context)
    const message = (elementContexts.length ? elementContexts.join('\n') + '\n' : '') + editInput.trim()
    const screenshotFilename = attachedScreenshot?.filename
    await deps.stopVersionPreview()

    setEditInput('')
    if (editInputRef.current) {
      editInputRef.current.style.height = 'auto'
    }
    setAttachedScreenshot(null)  // Clear the attached screenshot
    setAttachedElements([])
    setFreshThread(false)

    const threadLabel = newThread ? ' (new thread, context cleared)' : (deps.hasConversation ? ' (continuing)' : '')
    const screenshotLabel = screenshotFilename ? ' 📷' : ''
    const elementLabel = attachedElements.length ? ` · ${attachedElements.map(a => a.label).join(', ')}` : ''
    setEditLogs(prev => [...prev, {type: 'user', content: editInput.trim() + elementLabel + threadLabel + screenshotLabel}])
    setEditLoading(true)
    deps.setActiveFiles([])

    try {
      const response = await api.chat.stream(deps.apiUrl, deps.currentProjectId, {
        message,
        new_thread: newThread,
        screenshot: screenshotFilename  // Include screenshot reference if attached
      }, deps.projectStreamSignal().signal)

      if (!response.ok) {
        const err = await readJsonOrEmpty<ErrorBody>(response)
        setEditLogs(prev => [...prev, { type: 'error', content: errorMessage(err, `Request failed (${response.status})`) }])
        return
      }

      const filesModified: string[] = []
      // A preview that was already down stays down: with no dev server the
      // backend restarts nothing and sends no preview_unavailable, so the
      // edit must not be announced as ready or refresh a preview that is gone.
      let previewError: string | null = deps.previewUnavailable

      await readSseStream<StreamEvent>(response, data => {
        // Track thread status
        if (data.thread === 'new_thread') {
          deps.setHasConversation(false)
        }
        // Track file operations
        if (data.type === 'file_write' || data.type === 'file_edit') {
          const file = data.file.replace(/^.*\//, '')
          if (!filesModified.includes(file)) filesModified.push(file)
          deps.setActiveFiles(prev => {
            if (!prev.includes(file)) return [...prev.slice(-4), file]
            return prev
          })
        }
        if (data.type === 'output') {
          setEditLogs(prev => [...prev, {type: 'detail', content: data.text}])
        }
        if (data.status === 'restarting') {
          setEditLogs(prev => [...prev, {type: 'detail', content: '🔄 Refreshing dev server...'}])
        }
        const warning = streamWarning(data)
        if (warning) setEditLogs(prev => [...prev, {type: 'error', content: `⚠ ${warning}`}])
        const unavailable = previewUnavailable(data)
        if (unavailable) {
          previewError = unavailable
          deps.setPreviewUnavailable(unavailable)
          setEditLogs(prev => [...prev, {type: 'error', content: `⚠ ${PREVIEW_UNAVAILABLE_TITLE}: ${unavailable}`}])
        }
        if (data.status === 'version' && data.version) {
          const version = data.version
          deps.setCurrentVersion(version.version)
          // Refresh the list from the same event as the header, whatever tab
          // is showing: deps are read once, at submit, so "is Versions open?"
          // would be the answer from before the run, and a list opened
          // mid-run would keep the previous version marked current.
          deps.fetchHistory()
          if (version.kind === 'failed') {
            setEditLogs(prev => [...prev, {type: 'error', content: `⚠ v${version.version} saved with errors — rewind from Versions if needed`}])
          }
        }
        if (data.status === 'complete') {
          // changed === false: the run changed no project files, so the
          // backend saved no version and did not restart the dev server.
          // (An absent flag keeps the old behaviour.)
          const unchanged = data.changed === false
          const summary = unchanged
            ? NO_CHANGES_MESSAGE
            : `✓ Modified: ${filesModified.join(', ') || 'Done'}`
          setEditLogs(prev => [...prev, {type: 'complete', content: summary}])
          deps.setActiveFiles([])
          deps.setHasConversation(true)  // Mark that we now have conversation history
          // Refresh preview after the server restart completes. Nothing
          // changed and no restart ran, so a reload would only lose state;
          // a preview that did not come back shows the Retry panel instead.
          if (!unchanged && !previewError) setTimeout(deps.refreshPreview, 2000)
          // Show native notification (works even when app is in background)
          if (window.noCodeFrontendBuilder?.showNotification) {
            window.noCodeFrontendBuilder.showNotification(
              unchanged ? 'Kiro replied' : previewError ? 'Preview unavailable' : '✨ Updates complete!',
              unchanged
                ? NO_CHANGES_MESSAGE
                : previewError
                  ? 'Your changes were saved, but the preview could not restart.'
                  : filesModified.length > 0
                    ? `Modified: ${filesModified.slice(0, 3).join(', ')}${filesModified.length > 3 ? '...' : ''}`
                    : 'Your changes are ready!'
            )
          }
        }
        if (data.error) setEditLogs(prev => [...prev, {type: 'error', content: data.error}])
      })
    } catch (error) {
      if (!deps.isAbort(error)) setEditLogs(prev => [...prev, {type: 'error', content: `${error}`}])
    } finally {
      setEditLoading(false)
    }
  }

  const sendAskMessage = async () => {
    const deps = getDeps()
    if (!editInput.trim() || editLoading || !deps.currentProjectId) return
    if (!(await deps.ensureKiroAuth())) return
    const question = (attachedElements.length ? attachedElements.map(a => a.context).join('\n') + '\n' : '') + editInput.trim()
    setEditInput('')
    if (editInputRef.current) editInputRef.current.style.height = 'auto'
    setAttachedElements([])
    setEditLogs(prev => [...prev, { type: 'ask', content: editInput.trim() }])
    setEditLoading(true)
    try {
      const response = await api.chat.askStream(deps.apiUrl, deps.currentProjectId, question, deps.projectStreamSignal().signal)
      if (!response.ok) {
        const err = await readJsonOrEmpty<ErrorBody>(response)
        setEditLogs(prev => [...prev, { type: 'error', content: errorMessage(err, `Ask failed (${response.status})`) }])
        return
      }
      let answered = false
      let errored = false
      await readSseStream<StreamEvent>(response, data => {
        if (data.status === 'warning') {
          setEditLogs(prev => [...prev, { type: 'error', content: `⚠ ${data.message}` }])
          if (data.version) {
            deps.setCurrentVersion(data.version.version)
            deps.fetchHistory()
          }
        }
        if (data.status === 'complete') {
          answered = true
          setEditLogs(prev => [...prev, { type: 'answer', content: data.answer || 'Kiro did not return an answer.' }])
        }
        if (data.error) {
          errored = true
          setEditLogs(prev => [...prev, { type: 'error', content: data.error }])
        }
      })
      // An error already says why there is no answer (e.g. Kiro is busy).
      if (!answered && !errored) setEditLogs(prev => [...prev, { type: 'error', content: 'Ask ended without an answer.' }])
    } catch (error) {
      setEditLogs(prev => [...prev, { type: 'error', content: `${error}` }])
    } finally {
      setEditLoading(false)
    }
  }

  // "Make this change": flip to Build with the answer quoted so the user can trim it before sending.
  const makeThisChange = (answer: string) => {
    const quoted = answer.trim().split('\n').map(l => `> ${l}`).join('\n')
    setComposerMode('build')
    setEditInput(`Make this change:\n\n${quoted}\n\n`)
    requestAnimationFrame(() => {
      const el = editInputRef.current
      if (!el) return
      el.focus()
      el.style.height = 'auto'
      el.style.height = Math.min(el.scrollHeight, 200) + 'px'
      el.setSelectionRange(el.value.length, el.value.length)
    })
  }

  return {
    editInput, setEditInput,
    editLogs, setEditLogs,
    editLoading, setEditLoading,
    composerMode, setComposerMode,
    freshThread, setFreshThread,
    attachedScreenshot, setAttachedScreenshot,
    attachedElements, setAttachedElements,
    editInputRef,
    sendEditMessage,
    sendAskMessage,
    makeThisChange,
  }
}
