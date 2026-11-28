// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { AlertTriangle, Loader2, RotateCw } from 'lucide-react'
import { PREVIEW_UNAVAILABLE_TITLE } from '@/lib/previewStatus'

interface PreviewUnavailableProps {
  message: string
  retrying: boolean
  onRetry: () => void
}

/** Shown in place of the preview when the source is saved but no dev server is up. */
export function PreviewUnavailable({ message, retrying, onRetry }: PreviewUnavailableProps) {
  return (
    <div role="alert" className="w-full h-full flex flex-col items-center justify-center gap-3 px-6 text-center">
      <AlertTriangle className="w-6 h-6 text-amber-400" aria-hidden="true" />
      <p className="text-fg-80 text-sm font-medium">{PREVIEW_UNAVAILABLE_TITLE}</p>
      <p className="text-fg-50 text-xs max-w-md">{message}</p>
      <button
        onClick={onRetry}
        disabled={retrying}
        className="px-4 py-2 rounded-lg text-sm font-medium bg-violet-600 hover:bg-violet-500 text-white transition-colors flex items-center gap-2 disabled:opacity-40 disabled:cursor-not-allowed disabled:hover:bg-violet-600"
      >
        {retrying ? <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" /> : <RotateCw className="w-4 h-4" aria-hidden="true" />}
        {retrying ? 'Retrying preview…' : 'Retry preview'}
      </button>
    </div>
  )
}
