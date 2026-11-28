// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// The "source saved, preview unavailable" state and its Retry preview action.
// The build, chat and rewind streams set it when the dev server did not come
// back; Retry asks the existing start endpoint for a fresh server. The retry
// request is project-scoped, so leaving the project aborts it.

import { useState } from 'react'
import { api } from '@/lib/api'
import { startFailureMessage } from '@/lib/previewStatus'

export type PreviewRecoveryDeps = {
  apiUrl: string
  currentProjectId: string | null
  setPreviewUrl: (url: string | null) => void
  projectStreamSignal: () => AbortController
  projectStreamsRef: { current: Set<AbortController> }
}

export function usePreviewRecovery(getDeps: () => PreviewRecoveryDeps) {
  const [previewUnavailable, setUnavailable] = useState<string | null>(null)
  const [retryingPreview, setRetryingPreview] = useState(false)

  /** Show the panel with a reason (dropping the dead preview URL), or clear it with null. */
  const setPreviewUnavailable = (message: string | null) => {
    setUnavailable(message)
    if (message) getDeps().setPreviewUrl(null)
  }

  const retryPreview = async () => {
    const deps = getDeps()
    if (!deps.currentProjectId || retryingPreview) return
    setRetryingPreview(true)
    const controller = deps.projectStreamSignal()
    try {
      const { data } = await api.projects.start(deps.apiUrl, deps.currentProjectId, controller.signal)
      if (controller.signal.aborted) return
      if (data.url) {
        setUnavailable(null)
        deps.setPreviewUrl(data.url)
      } else {
        setUnavailable(startFailureMessage(data))
      }
    } catch (error) {
      if (!controller.signal.aborted) setUnavailable(`The preview server could not start: ${error}`)
    } finally {
      deps.projectStreamsRef.current.delete(controller)
      setRetryingPreview(false)
    }
  }

  return { previewUnavailable, setPreviewUnavailable, retryingPreview, retryPreview }
}
