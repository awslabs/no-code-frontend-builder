// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

type RecordValue = Record<string, unknown>

export const MAX_INLINE_TEXT_LENGTH = 20_000

export type PreviewElement = {
  selector: string
  text: string
  componentChain: string
  loc: string | null
  locIsAncestor: boolean
  textKind: 'children' | 'placeholder' | null
  placeholder: string
  rect: { top: number; left: number; width: number; height: number }
}
export type A11yViolation = {
  id: string; impact: string; description: string; help: string; nodes: number; targets: string[]
}
export type PreviewRuntimeError = {
  kind: string; message: string; stack: string; source: string
  line: number | null; col: number | null; time: number
}
type PreviewMessage =
  | ({ type: 'ncfb:element-selected' } & PreviewElement)
  | { type: 'ncfb:text-edited'; loc: string; old: string; new: string; nonce: string | null }
  | { type: 'ncfb:text-edit-rejected' }
  | { type: 'ncfb:text-edit-cancelled'; reason?: 'not-editable' }
  | { type: 'ncfb:request-disable' }
  | { type: 'ncfb:a11y-results'; path: string | null; error: string | null; score: number | null; violations: A11yViolation[] }
  | { type: 'ncfb:theme-applied'; mode: 'dark' | 'light' | null; changed: boolean }
  | { type: 'ncfb:route-changed'; path: string }
  /** The preview's effective colour scheme flipped (either toggle). */
  | { type: 'ncfb:theme-changed'; dark: boolean }
  | ({ type: 'ncfb:runtime-error' } & PreviewRuntimeError)

const record = (v: unknown): v is RecordValue => v !== null && typeof v === 'object' && !Array.isArray(v)
const text = (v: unknown, max = 2000): v is string => typeof v === 'string' && v.length <= max
const number = (v: unknown, min: number, max: number): v is number =>
  typeof v === 'number' && Number.isFinite(v) && v >= min && v <= max
const integer = (v: unknown, max: number): v is number => number(v, 0, max) && Number.isInteger(v)
const optionalText = (v: unknown, max = 2000): v is string | null | undefined => v === undefined || v === null || text(v, max)
// Count Unicode code points, matching Python's len(), not UTF-16 code units.
const editText = (v: unknown): v is string => typeof v === 'string' &&
  v.length <= MAX_INLINE_TEXT_LENGTH * 2 && Array.from(v).length <= MAX_INLINE_TEXT_LENGTH

// An origin alone also admits sibling windows and frames on that dev server.
export function isPreviewMessageSource(
  event: Pick<MessageEvent<unknown>, 'origin' | 'source'>,
  previewUrl: string | null,
  source: Window | null | undefined,
): boolean {
  if (!previewUrl || !source || event.source !== source) return false
  try {
    const url = new URL(previewUrl)
    return (url.protocol === 'http:' || url.protocol === 'https:') && event.origin === url.origin
  } catch {
    return false
  }
}

function parseViolation(v: unknown): A11yViolation | null {
  if (!record(v) || !text(v.id, 200) || !optionalText(v.impact, 32) ||
      !text(v.description) || !text(v.help) || !integer(v.nodes, 1_000_000) ||
      !Array.isArray(v.targets) || v.targets.length > 10 || ![...v.targets].every(t => text(t))) return null
  return {
    id: v.id, impact: v.impact ?? 'unknown',
    description: v.description, help: v.help, nodes: v.nodes, targets: v.targets,
  }
}

/** Reject malformed payloads before any React state or source-edit side effect. */
export function parsePreviewMessage(value: unknown): PreviewMessage | null {
  if (!record(value)) return null
  const d = value
  switch (d.type) {
    case 'ncfb:element-selected': {
      if (!text(d.selector) || !text(d.text) || !text(d.componentChain) ||
          !optionalText(d.loc) || (d.placeholder != null && !editText(d.placeholder)) ||
          (d.locIsAncestor !== undefined && typeof d.locIsAncestor !== 'boolean') ||
          (d.textKind != null && d.textKind !== 'children' && d.textKind !== 'placeholder')) return null
      const r = d.rect
      if (!record(r) || !number(r.top, -1_000_000, 1_000_000) || !number(r.left, -1_000_000, 1_000_000) ||
          !number(r.width, 0, 1_000_000) || !number(r.height, 0, 1_000_000)) return null
      return {
        type: d.type, selector: d.selector, text: d.text, componentChain: d.componentChain,
        loc: d.loc ?? null, locIsAncestor: d.locIsAncestor ?? false,
        textKind: d.textKind ?? null, placeholder: d.placeholder ?? '',
        rect: { top: r.top, left: r.left, width: r.width, height: r.height },
      }
    }
    case 'ncfb:text-edited':
      if (!text(d.loc) || !d.loc || typeof d.old !== 'string' || typeof d.new !== 'string' || !d.new ||
          (d.kind !== undefined && d.kind !== 'children') || !optionalText(d.nonce, 64)) return null
      // Return only a fixed rejection signal; never store the oversized payload.
      if (!editText(d.old) || !editText(d.new)) return { type: 'ncfb:text-edit-rejected' }
      return { type: d.type, loc: d.loc, old: d.old, new: d.new, nonce: d.nonce ?? null }
    case 'ncfb:text-edit-cancelled':
      if (d.reason !== undefined && d.reason !== 'not-editable') return null
      return { type: d.type, reason: d.reason }
    case 'ncfb:request-disable':
      return { type: d.type }
    case 'ncfb:a11y-results': {
      if (!optionalText(d.path) || !optionalText(d.error)) return null
      const path = d.path ?? null
      if (typeof d.error === 'string' && d.error) {
        return { type: d.type, path, error: d.error, score: null, violations: [] }
      }
      if (!number(d.score, 0, 100) || !Array.isArray(d.violations) || d.violations.length > 256) return null
      const violations: A11yViolation[] = []
      for (const raw of d.violations) {
        const violation = parseViolation(raw)
        if (!violation) return null
        violations.push(violation)
      }
      return { type: d.type, path, error: null, score: d.score, violations }
    }
    case 'ncfb:theme-applied':
      if ((d.mode !== null && d.mode !== 'dark' && d.mode !== 'light') || typeof d.changed !== 'boolean') return null
      return { type: d.type, mode: d.mode, changed: d.changed }
    case 'ncfb:route-changed':
      return text(d.path) ? { type: d.type, path: d.path } : null
    case 'ncfb:theme-changed':
      return typeof d.dark === 'boolean' ? { type: d.type, dark: d.dark } : null
    case 'ncfb:runtime-error': {
      if (!text(d.kind, 64) || !text(d.message) || !optionalText(d.stack, 6000) ||
          !optionalText(d.source) || (d.line != null && !integer(d.line, 10_000_000)) ||
          (d.col != null && !integer(d.col, 10_000_000)) || !integer(d.time, 8_640_000_000_000_000)) return null
      return {
        type: d.type, kind: d.kind, message: d.message,
        stack: d.stack ?? '', source: d.source ?? '',
        line: d.line ?? null, col: d.col ?? null, time: d.time,
      }
    }
    default:
      return null
  }
}

// ---------------------------------------------------------------------------
// Inline-edit correlation
//
// The renderer applies an `ncfb:text-edited` reply by issuing a real source
// rewrite over its token-authenticated connection. Any script in the preview
// origin (the agent-authored app, a dependency it pulls in) can post that
// message, so the reply must be tied to an edit the user actually started:
// the renderer mints a nonce when it posts `ncfb:edit-text`, the plugin echoes
// it, and a reply is applied only if an edit is pending, the loc matches and
// the nonce matches — once. Everything else is dropped.
// ---------------------------------------------------------------------------

export type PendingInlineEdit = { loc: string; nonce: string }

export function mintInlineEditNonce(): string {
  const bytes = new Uint8Array(16)
  globalThis.crypto.getRandomValues(bytes)
  return Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('')
}

export type InlineEditSession = {
  /** Record a new pending edit, replacing any earlier one. Returns its nonce. */
  begin(loc: string): string
  /** Forget the pending edit (cancelled, rejected, inspector closed). */
  clear(): void
  /** True if an edit is currently pending. */
  pending(): boolean
  /**
   * Consume the pending edit if `reply` correlates with it. Returns true and
   * clears the pending state on a match; returns false and leaves it
   * untouched otherwise, so a forged reply cannot cancel a legitimate one.
   */
  consume(reply: { loc: string; nonce: string | null }): boolean
}

export function createInlineEditSession(mint: () => string = mintInlineEditNonce): InlineEditSession {
  let current: PendingInlineEdit | null = null
  return {
    begin(loc) {
      current = { loc, nonce: mint() }
      return current.nonce
    },
    clear() { current = null },
    pending() { return current !== null },
    consume(reply) {
      if (!current || reply.nonce === null || reply.loc !== current.loc || reply.nonce !== current.nonce) {
        return false
      }
      current = null
      return true
    },
  }
}
