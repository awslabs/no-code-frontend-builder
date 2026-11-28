// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// How the build, chat and rewind streams report the live preview.
//
// Warnings arrive as { status: 'warning' } (the dev-server restart, a failed
// first-build install, Ask) or as the older { type: 'warning' }. A restart
// that could not bring the preview back sends { status: 'preview_unavailable' }:
// the source is saved, but there is nothing to show until the preview is
// retried through the start endpoint.

type PreviewEvent = { status?: string; type?: string; message?: string }

export const PREVIEW_UNAVAILABLE_TITLE = 'Source saved, preview unavailable'

/** The message of a stream warning, whichever field marks it; otherwise null. */
export function streamWarning(event: PreviewEvent): string | null {
  if (event.type !== 'warning' && event.status !== 'warning') return null
  return event.message || 'Warning'
}

/** Why the preview could not (re)start, when the event says so; otherwise null. */
export function previewUnavailable(event: PreviewEvent): string | null {
  if (event.status !== 'preview_unavailable') return null
  return event.message || 'The preview server could not start.'
}

/** Panel text for a failed start request: its error, then its hint. */
export function startFailureMessage(body: { error?: string; hint?: string } | null | undefined): string {
  const parts = [body?.error || 'The preview server could not start.', body?.hint]
  return parts.filter(Boolean).join(' ')
}

/** The desktop notification for a finished build. */
export function buildNotification(name: string, previewError: string | null): { title: string; body: string } {
  return previewError
    ? { title: 'Preview unavailable', body: `${name} was saved, but its preview could not start. Open it to retry the preview.` }
    : { title: '✨ Your app is ready!', body: `${name} has been built. Come take a look!` }
}
