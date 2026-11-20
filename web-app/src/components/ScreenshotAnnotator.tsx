// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useRef, useState } from 'react'
import { MoveUpRight, Square, Type, Undo2, Eraser, Loader2, X } from 'lucide-react'

// ---------------------------------------------------------------------------
// Screenshot annotation: arrow / rectangle / text on a canvas, rasterized to a
// new PNG on Done. Plain Canvas 2D — no dependencies.
// ---------------------------------------------------------------------------

type Tool = 'arrow' | 'rect' | 'text'
type Pt = { x: number; y: number }
type Mark =
  | { kind: 'arrow'; from: Pt; to: Pt; color: string }
  | { kind: 'rect'; from: Pt; to: Pt; color: string }
  | { kind: 'text'; at: Pt; text: string; color: string }

const COLORS = ['#ef4444', '#f59e0b', '#22c55e', '#3b82f6', '#ffffff', '#111111']
const STROKE = 4

interface ScreenshotAnnotatorProps {
  /** Data URL of the screenshot to annotate. */
  src: string
  onCancel: () => void
  /** Receives the annotated image as a PNG data URL. */
  onDone: (dataUrl: string) => Promise<void> | void
}

function drawMark(ctx: CanvasRenderingContext2D, m: Mark, scale: number) {
  ctx.save()
  ctx.strokeStyle = m.color
  ctx.fillStyle = m.color
  ctx.lineWidth = STROKE * scale
  ctx.lineCap = 'round'
  ctx.lineJoin = 'round'
  ctx.shadowColor = 'rgba(0,0,0,0.45)'
  ctx.shadowBlur = 3 * scale

  if (m.kind === 'rect') {
    const x = Math.min(m.from.x, m.to.x), y = Math.min(m.from.y, m.to.y)
    const w = Math.abs(m.to.x - m.from.x), h = Math.abs(m.to.y - m.from.y)
    ctx.strokeRect(x, y, w, h)
  } else if (m.kind === 'arrow') {
    const { from, to } = m
    const angle = Math.atan2(to.y - from.y, to.x - from.x)
    const head = 16 * scale
    ctx.beginPath(); ctx.moveTo(from.x, from.y); ctx.lineTo(to.x, to.y); ctx.stroke()
    ctx.beginPath()
    ctx.moveTo(to.x, to.y)
    ctx.lineTo(to.x - head * Math.cos(angle - Math.PI / 6), to.y - head * Math.sin(angle - Math.PI / 6))
    ctx.lineTo(to.x - head * Math.cos(angle + Math.PI / 6), to.y - head * Math.sin(angle + Math.PI / 6))
    ctx.closePath(); ctx.fill()
  } else {
    const size = 18 * scale
    ctx.font = `600 ${size}px -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif`
    ctx.textBaseline = 'top'
    const pad = 6 * scale
    const w = ctx.measureText(m.text).width
    // Label background for legibility over any UI
    ctx.shadowBlur = 0
    ctx.fillStyle = 'rgba(0,0,0,0.65)'
    ctx.fillRect(m.at.x - pad, m.at.y - pad, w + pad * 2, size + pad * 2)
    ctx.fillStyle = m.color
    ctx.fillText(m.text, m.at.x, m.at.y)
  }
  ctx.restore()
}

export function ScreenshotAnnotator({ src, onCancel, onDone }: ScreenshotAnnotatorProps) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const imgRef = useRef<HTMLImageElement | null>(null)
  const [ready, setReady] = useState(false)
  const [tool, setTool] = useState<Tool>('arrow')
  const [color, setColor] = useState(COLORS[0])
  const [marks, setMarks] = useState<Mark[]>([])
  const [draft, setDraft] = useState<Mark | null>(null)
  const [textPrompt, setTextPrompt] = useState<{ at: Pt; value: string } | null>(null)
  const [saving, setSaving] = useState(false)
  const dragStart = useRef<Pt | null>(null)

  // Load the image once; the canvas is sized to the image's natural pixels so
  // the exported PNG keeps full resolution regardless of on-screen scaling.
  useEffect(() => {
    const img = new Image()
    img.onload = () => { imgRef.current = img; setReady(true) }
    img.src = src
  }, [src])

  useEffect(() => {
    const canvas = canvasRef.current, img = imgRef.current
    if (!canvas || !img || !ready) return
    canvas.width = img.naturalWidth
    canvas.height = img.naturalHeight
    const ctx = canvas.getContext('2d')!
    ctx.drawImage(img, 0, 0)
    // Scale strokes/text by image-px-per-CSS-px so annotations look the same
    // size regardless of the capture's device pixel ratio (2x retina captures
    // used to get half-size, near-illegible marks).
    const rect = canvas.getBoundingClientRect()
    const scale = rect.width > 0 ? Math.max(1, canvas.width / rect.width) : 1
    for (const m of marks) drawMark(ctx, m, scale)
    if (draft) drawMark(ctx, draft, scale)
  }, [ready, marks, draft])

  // Map a pointer event to image-pixel coordinates
  const toImagePt = (e: React.PointerEvent<HTMLCanvasElement>): Pt => {
    const canvas = canvasRef.current!
    const r = canvas.getBoundingClientRect()
    return {
      x: Math.round((e.clientX - r.left) * (canvas.width / r.width)),
      y: Math.round((e.clientY - r.top) * (canvas.height / r.height)),
    }
  }

  const onPointerDown = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (textPrompt) return
    const p = toImagePt(e)
    if (tool === 'text') {
      // Cancelling the pointerdown suppresses the press's compatibility mouse
      // events, whose default action would move focus to the canvas and blur
      // the label input the moment it mounts (its onBlur commits the text).
      e.preventDefault()
      setTextPrompt({ at: p, value: '' })
      return
    }
    dragStart.current = p
    ;(e.target as HTMLElement).setPointerCapture(e.pointerId)
  }
  const onPointerMove = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (!dragStart.current) return
    const p = toImagePt(e)
    setDraft(tool === 'rect' ? { kind: 'rect', from: dragStart.current, to: p, color } : { kind: 'arrow', from: dragStart.current, to: p, color })
  }
  const onPointerUp = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (!dragStart.current) return
    const p = toImagePt(e)
    const from = dragStart.current
    dragStart.current = null
    setDraft(null)
    // Ignore accidental clicks with no drag
    if (Math.hypot(p.x - from.x, p.y - from.y) < 4) return
    setMarks(prev => [...prev, tool === 'rect' ? { kind: 'rect', from, to: p, color } : { kind: 'arrow', from, to: p, color }])
  }

  const commitText = () => {
    if (textPrompt && textPrompt.value.trim()) {
      setMarks(prev => [...prev, { kind: 'text', at: textPrompt.at, text: textPrompt.value.trim().slice(0, 120), color }])
    }
    setTextPrompt(null)
  }

  const done = async () => {
    const canvas = canvasRef.current
    if (!canvas || saving) return
    setSaving(true)
    try {
      await onDone(canvas.toDataURL('image/png'))
    } finally {
      setSaving(false)
    }
  }

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (textPrompt) return
      if (e.key === 'Escape') onCancel()
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'z') { e.preventDefault(); setMarks(m => m.slice(0, -1)) }
      if (e.key === 'a') setTool('arrow')
      if (e.key === 'r') setTool('rect')
      if (e.key === 't') setTool('text')
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onCancel, textPrompt])

  const toolBtn = (t: Tool, Icon: typeof Square, label: string, key: string) => (
    <button
      onClick={() => setTool(t)}
      className={`px-2.5 py-1.5 rounded-lg text-xs font-medium flex items-center gap-1.5 transition-colors ${tool === t ? 'bg-violet-500/25 text-violet-200' : 'text-fg-60 hover:text-white hover:bg-surface-3'}`}
      title={`${label} (${key})`}
    >
      <Icon className="w-3.5 h-3.5" /> {label}
    </button>
  )

  return (
    <div className="fixed inset-0 z-[110] bg-scrim flex items-center justify-center p-6" onClick={onCancel}>
      <div className="bg-elevated rounded-xl border border-line-2 max-w-[92vw] max-h-[92vh] flex flex-col shadow-2xl" onClick={e => e.stopPropagation()}>
        {/* Toolbar */}
        <div className="flex items-center justify-between gap-3 px-3 py-2 border-b border-line-2">
          <div className="flex items-center gap-1">
            {toolBtn('arrow', MoveUpRight, 'Arrow', 'A')}
            {toolBtn('rect', Square, 'Box', 'R')}
            {toolBtn('text', Type, 'Text', 'T')}
            <div className="w-px h-5 bg-surface-3 mx-1" />
            {COLORS.map(c => (
              <button
                key={c}
                onClick={() => setColor(c)}
                className={`w-5 h-5 rounded-full border-2 transition-transform ${color === c ? 'border-line-3 scale-110' : 'border-line-3 hover:scale-105'}`}
                style={{ background: c }}
                title={c}
                aria-label={`Color ${c}`}
              />
            ))}
            <div className="w-px h-5 bg-surface-3 mx-1" />
            <button onClick={() => setMarks(m => m.slice(0, -1))} disabled={marks.length === 0} className="p-1.5 rounded-lg text-fg-60 hover:text-fg hover:bg-surface-3 disabled:opacity-30" title="Undo (⌘Z)"><Undo2 className="w-3.5 h-3.5" /></button>
            <button onClick={() => setMarks([])} disabled={marks.length === 0} className="p-1.5 rounded-lg text-fg-60 hover:text-fg hover:bg-surface-3 disabled:opacity-30" title="Clear all"><Eraser className="w-3.5 h-3.5" /></button>
          </div>
          <div className="flex items-center gap-2">
            <span className="text-[11px] text-fg-30 hidden sm:inline">Drag to draw · click to place text</span>
            <button onClick={onCancel} className="px-3 py-1.5 text-xs text-fg-60 hover:text-fg">Cancel</button>
            <button
              onClick={done}
              disabled={!ready || saving}
              className="px-3 py-1.5 text-xs font-medium bg-violet-600 hover:bg-violet-700 text-white rounded-lg disabled:opacity-40 flex items-center gap-1.5"
            >
              {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : null}
              {marks.length > 0 ? 'Done' : 'Use without changes'}
            </button>
          </div>
        </div>

        {/* Canvas */}
        <div className="relative overflow-auto p-3 flex items-center justify-center min-h-[200px]">
          {!ready && <Loader2 className="w-6 h-6 animate-spin text-fg-40" />}
          <canvas
            ref={canvasRef}
            onPointerDown={onPointerDown}
            onPointerMove={onPointerMove}
            onPointerUp={onPointerUp}
            className={`max-w-[88vw] max-h-[78vh] rounded-lg border border-line-2 touch-none ${ready ? '' : 'hidden'} ${tool === 'text' ? 'cursor-text' : 'cursor-crosshair'}`}
          />
          {textPrompt && canvasRef.current && (
            <div
              className="absolute z-10 flex items-center gap-1 bg-elevated border border-line-3 rounded-lg p-1 shadow-xl"
              style={(() => {
                const c = canvasRef.current!, r = c.getBoundingClientRect(), pr = c.parentElement!.getBoundingClientRect()
                return { left: r.left - pr.left + textPrompt.at.x * (r.width / c.width), top: r.top - pr.top + textPrompt.at.y * (r.height / c.height) }
              })()}
            >
              <input
                autoFocus
                value={textPrompt.value}
                onChange={e => setTextPrompt({ ...textPrompt, value: e.target.value })}
                onKeyDown={e => { if (e.key === 'Enter') commitText(); if (e.key === 'Escape') setTextPrompt(null) }}
                onBlur={commitText}
                placeholder="Label…"
                className="bg-transparent text-sm text-fg px-2 py-1 outline-none w-48"
              />
              <button onMouseDown={e => e.preventDefault()} onClick={() => setTextPrompt(null)} className="p-1 text-fg-40 hover:text-fg"><X className="w-3.5 h-3.5" /></button>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
