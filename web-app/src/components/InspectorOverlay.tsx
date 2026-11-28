// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useState, useRef, useEffect, useCallback } from 'react'
import { X, Send, Crosshair, Pencil, Database, FileCode2 } from 'lucide-react'
import { api } from '@/lib/api'

/**
 * Element metadata posted by the inspector script inside the preview iframe.
 */
export type InspectorElement = {
  selector: string
  text: string
  componentChain: string
  /** `src/pages/Home.tsx:42:7` from the dev-only source-tags plugin, if present. */
  loc?: string | null
  /** True when `loc` belongs to an ancestor rather than the clicked element itself. */
  locIsAncestor?: boolean
  /** Which literal text on this element can be edited in place, if any. */
  textKind?: 'children' | 'placeholder' | null
  placeholder?: string
  rect: { top: number; left: number; width: number; height: number }
}

type Props = {
  /** The selected element (null = nothing selected yet, popover hidden). */
  element: InspectorElement | null
  /** Bounding rect of the iframe element in the page, used to offset the overlay. */
  iframeRect: DOMRect | null
  apiUrl: string
  projectId: string | null
  /** Called when the user submits a comment. The string is appended to editInput. */
  /** Element context (label, location, source excerpt) and the user's comment, separately. */
  onComment: (context: string, comment: string) => void
  /** Start editing the element's text in place (children literal). */
  onEditText: (loc: string) => void
  /** Apply a new placeholder to an input/textarea. */
  onEditPlaceholder: (loc: string, oldText: string, newText: string) => void
  /** The text is data-driven — try to open it in the Data editor. */
  onEditInData: (text: string) => void
  /** Reveal the source location in the code view (wired when the code view exists). */
  onRevealInCode?: (file: string, line: number) => void
  /** Called when the user dismisses the popover without commenting. */
  onDismiss: () => void
}

type Excerpt = { line: number; text: string }[]

/** `src/pages/Home.tsx:42:7` → `{ file, line, short: 'Home.tsx:42' }` */
function parseLoc(loc: string | null | undefined) {
  if (!loc) return null
  const m = /^(.+):(\d+):(\d+)$/.exec(loc)
  if (!m) return null
  const file = m[1]
  const line = Number(m[2])
  return { file, line, short: `${file.split('/').pop()}:${line}` }
}

/**
 * Renderer-owned overlay positioned over the preview iframe.
 *
 * Renders:
 * 1. A translucent highlight rectangle over the selected element.
 * 2. A popover anchored below the highlight with source location, quick
 *    actions (edit text in place, edit in data, reveal in code) and a comment input.
 *
 * The component lives outside the iframe — no CSS clash, no z-index fight.
 */
export function InspectorOverlay({
  element, iframeRect, apiUrl, projectId,
  onComment, onEditText, onEditPlaceholder, onEditInData, onRevealInCode, onDismiss,
}: Props) {
  const [comment, setComment] = useState('')
  const [excerpt, setExcerpt] = useState<Excerpt | null>(null)
  const [placeholderDraft, setPlaceholderDraft] = useState<string | null>(null)
  const inputRef = useRef<HTMLInputElement>(null)

  const elementKey = element ? `${element.selector}-${element.rect.top}-${element.rect.left}` : ''
  const loc = parseLoc(element?.loc)

  useEffect(() => {
    if (element) {
      setPlaceholderDraft(null)
      requestAnimationFrame(() => inputRef.current?.focus())
    }
  }, [element])

  // Fetch a 3-line excerpt around the tagged line so comments carry real source context.
  useEffect(() => {
    setExcerpt(null)
    if (!loc || !projectId) return
    const ctrl = new AbortController()
    api.source.context(apiUrl, projectId, loc.file, loc.line, ctrl.signal)
      .then(r => { if (r.ok && r.data?.excerpt) setExcerpt(r.data.excerpt) })
      .catch(() => {})
    return () => ctrl.abort()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [element?.loc, projectId, apiUrl])

  const submit = useCallback(() => {
    if (!comment.trim() || !element) return
    // Format: [Element: ComponentChain > selector @ file:line · text "snippet"]
    const parts: string[] = []
    if (element.componentChain) parts.push(element.componentChain)
    if (element.selector) parts.push(element.selector)
    const label = parts.join(' > ')
    const locPart = loc ? ` @ ${loc.file}:${loc.line}${element.locIsAncestor ? ' (parent component)' : ''}` : ''
    const textPart = element.text ? ` · text "${element.text}"` : ''
    let context = `[Element: ${label}${locPart}${textPart}]`
    if (excerpt && excerpt.length) {
      context += '\n' + excerpt.map(e => `  ${String(e.line).padStart(4)} | ${e.text}`).join('\n')
    }
    onComment(context, comment.trim())
    setComment('')
  }, [comment, element, onComment, loc, excerpt])

  if (!element || !iframeRect) return null

  const highlightStyle: React.CSSProperties = {
    position: 'fixed',
    top: iframeRect.top + element.rect.top,
    left: iframeRect.left + element.rect.left,
    width: element.rect.width,
    height: element.rect.height,
    border: '2px solid #8b5cf6',
    borderRadius: 4,
    background: 'rgba(139, 92, 246, 0.12)',
    pointerEvents: 'none',
    zIndex: 9998,
    transition: 'top 80ms ease, left 80ms ease, width 80ms ease, height 80ms ease',
  }

  // Anchor below the element; if that would leave the viewport (tall or
  // full-screen elements), place it above, and if neither fits, pin it inside
  // the iframe near the element's top. Always kept within the window.
  const POPOVER_W = 340
  const POPOVER_H = 200 // typical height; the box itself scrolls if it grows beyond the room left
  const margin = 8
  const elTop = iframeRect.top + element.rect.top
  const elBottom = elTop + element.rect.height
  let popoverTop = elBottom + margin
  if (popoverTop + POPOVER_H > window.innerHeight - margin) {
    popoverTop = elTop - margin - POPOVER_H
    if (popoverTop < margin) popoverTop = Math.max(margin, Math.min(elTop + margin, window.innerHeight - margin - POPOVER_H))
  }
  const popoverLeft = Math.max(margin, Math.min(iframeRect.left + element.rect.left, window.innerWidth - POPOVER_W - margin))
  const popoverStyle: React.CSSProperties = {
    position: 'fixed', top: popoverTop, left: popoverLeft, width: POPOVER_W, zIndex: 9999,
    maxHeight: Math.max(160, window.innerHeight - popoverTop - margin), overflowY: 'auto',
  }

  const label = [element.componentChain, element.selector].filter(Boolean).join(' > ')
  const hasText = !!element.text || !!element.placeholder
  const canEditChildren = element.textKind === 'children' && !!element.loc && !element.locIsAncestor
  const canEditPlaceholder = element.textKind === 'placeholder' && !!element.loc && !element.locIsAncestor
  const textFromCode = hasText && !canEditChildren && !canEditPlaceholder

  return (
    <>
      <div style={highlightStyle} />

      <div
        key={elementKey}
        style={popoverStyle}
        className="bg-elevated border border-violet-500/30 rounded-xl shadow-2xl shadow-black/20 backdrop-blur-xl overflow-hidden"
      >
        {/* Header */}
        <div className="flex items-center justify-between px-3 py-2 border-b border-line-2">
          <div className="flex items-center gap-1.5 min-w-0">
            <Crosshair className="w-3.5 h-3.5 text-violet-400 flex-shrink-0" />
            <span className="text-[11px] text-violet-300 truncate font-mono">{label}</span>
          </div>
          <div className="flex items-center gap-1 flex-shrink-0">
            {loc && (
              <button
                onClick={() => onRevealInCode?.(loc.file, loc.line)}
                disabled={!onRevealInCode}
                className="flex items-center gap-1 text-[10px] font-mono text-fg-40 hover:text-fg-80 disabled:hover:text-fg-40 px-1.5 py-0.5 rounded hover:bg-surface-2 transition-colors"
                title={onRevealInCode ? `Reveal ${loc.file}:${loc.line} in code` : `${loc.file}:${loc.line}`}
              >
                <FileCode2 className="w-3 h-3" />
                {loc.short}
              </button>
            )}
            <button onClick={onDismiss} className="p-0.5 hover:bg-surface-3 rounded transition-colors">
              <X className="w-3.5 h-3.5 text-fg-40" />
            </button>
          </div>
        </div>

        {/* Text snippet + quick actions */}
        {hasText && (
          <div className="px-3 py-1.5 border-b border-line-1 space-y-1.5">
            <div className="text-[11px] text-fg-40 truncate">
              "{element.text || element.placeholder}"
            </div>
            {canEditChildren && (
              <button
                onClick={() => element.loc && onEditText(element.loc)}
                className="flex items-center gap-1.5 text-[11px] text-emerald-300 hover:text-emerald-200 transition-colors"
                title="Change this text in place — no Kiro run"
              >
                <Pencil className="w-3 h-3" /> Edit text
              </button>
            )}
            {canEditPlaceholder && placeholderDraft === null && (
              <button
                onClick={() => setPlaceholderDraft(element.placeholder || '')}
                className="flex items-center gap-1.5 text-[11px] text-emerald-300 hover:text-emerald-200 transition-colors"
              >
                <Pencil className="w-3 h-3" /> Edit placeholder
              </button>
            )}
            {canEditPlaceholder && placeholderDraft !== null && (
              <div className="flex items-center gap-1.5">
                <input
                  autoFocus
                  value={placeholderDraft}
                  onChange={e => setPlaceholderDraft(e.target.value)}
                  onKeyDown={e => {
                    if (e.key === 'Enter' && element.loc && placeholderDraft.trim()) {
                      onEditPlaceholder(element.loc, element.placeholder || '', placeholderDraft.trim())
                    }
                    if (e.key === 'Escape') setPlaceholderDraft(null)
                  }}
                  className="flex-1 bg-surface-2 border border-emerald-500/30 rounded px-2 py-1 text-[11px] text-fg focus:outline-none"
                />
                <button
                  onClick={() => element.loc && placeholderDraft.trim() && onEditPlaceholder(element.loc, element.placeholder || '', placeholderDraft.trim())}
                  className="text-[11px] text-emerald-300 hover:text-emerald-200"
                >Save</button>
              </div>
            )}
            {textFromCode && (
              <div className="flex items-center gap-2 text-[10px] text-fg-40">
                <span>Text comes from code or data.</span>
                <button
                  onClick={() => onEditInData(element.text)}
                  className="flex items-center gap-1 text-sky-300 hover:text-sky-200 transition-colors"
                  title="Find this text in data/*.json and open the Data editor"
                >
                  <Database className="w-3 h-3" /> Edit in Data
                </button>
              </div>
            )}
          </div>
        )}

        {/* Comment input (= Ask Kiro) */}
        <div className="flex items-center gap-2 p-2">
          <input
            ref={inputRef}
            value={comment}
            onChange={(e) => setComment(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); submit() }
              if (e.key === 'Escape') onDismiss()
            }}
            placeholder={textFromCode ? 'Or ask Kiro to change it...' : 'Add a comment...'}
            className="flex-1 bg-surface-2 border border-line-2 rounded-lg px-3 py-1.5 text-sm text-fg placeholder:text-fg-30 focus:outline-none focus:border-violet-500/40"
          />
          <button
            onClick={submit}
            disabled={!comment.trim()}
            className="p-1.5 bg-violet-600 hover:bg-violet-500 disabled:opacity-30 rounded-lg transition-colors"
          >
            <Send className="w-3.5 h-3.5 text-fg" />
          </button>
        </div>
      </div>
    </>
  )
}
