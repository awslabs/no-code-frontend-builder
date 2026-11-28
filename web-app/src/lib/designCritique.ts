// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { readSseStream } from './sse.ts'

export type CritiqueFinding = {
  severity: string; category: string; title: string; description: string; file: string; fix: string
}

const FIELDS = ['severity', 'category', 'title', 'description', 'file', 'fix'] as const
const isFinding = (f: unknown): f is CritiqueFinding =>
  f !== null && typeof f === 'object' && FIELDS.every(k => typeof (f as Record<string, unknown>)[k] === 'string')

const MAX_ACTIVITY = 160

/**
 * Read a design-critique SSE stream.
 *
 * A review is a multi-minute Kiro run; `progress` events carry Kiro's
 * current tool step ("Reading src/App.tsx") so the UI can show it is alive.
 * That text comes from the agent and is rendered as text only.
 *
 * Stream callbacks are project-scoped, including a read already queued at abort.
 */
export async function readCritiqueStream(
  response: Response,
  signal: AbortSignal,
  onFindings: (findings: CritiqueFinding[], createdAt: string | null) => void,
  onError: (error: string) => void,
  onProgress?: (activity: string) => void,
) {
  if (signal.aborted) return
  if (!response.ok) throw new Error(`HTTP ${response.status}`)
  if (!response.body) throw new Error('Empty critique response')
  const handleEvent = (data: unknown) => {
    if (!data || typeof data !== 'object' || signal.aborted) return
    const event = data as { status?: unknown; findings?: unknown; error?: unknown; activity?: unknown; created_at?: unknown }
    if (event.status === 'progress' && typeof event.activity === 'string' && event.activity) {
      onProgress?.(event.activity.length > MAX_ACTIVITY ? event.activity.slice(0, MAX_ACTIVITY - 1) + '…' : event.activity)
    }
    if (event.status === 'complete' && Array.isArray(event.findings) && event.findings.every(isFinding)) {
      onFindings(event.findings, typeof event.created_at === 'string' ? event.created_at : null)
    }
    if (typeof event.error === 'string') onError(event.error)
  }
  await readSseStream(response, handleEvent, {
    signal,
    onTrailingEvent: handleEvent,
    rethrowEventErrors: true,
  })
}

/** The body of GET /design-critique, or null when it is not a saved review. */
export function parseSavedCritique(data: unknown): { findings: CritiqueFinding[]; createdAt: string } | null {
  if (!data || typeof data !== 'object') return null
  const d = data as { findings?: unknown; created_at?: unknown }
  if (!Array.isArray(d.findings) || typeof d.created_at !== 'string' || !d.findings.every(isFinding)) return null
  return { findings: d.findings, createdAt: d.created_at }
}

/** "5 min ago" for an ISO time, or null when it does not parse. */
export function reviewedAgo(iso: string, now = Date.now()): string | null {
  const t = Date.parse(iso)
  if (Number.isNaN(t)) return null
  const s = Math.max(0, Math.round((now - t) / 1000))
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.round(s / 60)} min ago`
  if (s < 86400) return `${Math.round(s / 3600)} h ago`
  const days = Math.round(s / 86400)
  return `${days} day${days === 1 ? '' : 's'} ago`
}

/** m:ss for an elapsed time in milliseconds. */
export function formatElapsed(ms: number): string {
  const s = Math.max(0, Math.floor(ms / 1000))
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}
