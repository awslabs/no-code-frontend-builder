// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The project's Documentation (ARCHITECTURE.md) as deck slides.
 *
 * The document is Kiro-generated Markdown with a predictable shape: an h1
 * title, h2 sections, paragraphs, pipe tables, bullet lists, and mermaid
 * diagrams. `parseDocBlocks` reduces it to those blocks; `docSlides` lays
 * them out on 13.333in × 7.5in slides, one h2 section per slide, continuing
 * onto further slides when a section does not fit.
 *
 * The same Slide[] feeds both the .pptx writer and the paged HTML that
 * Electron prints to PDF, so the two formats cannot drift. Each visual line
 * (paragraph, bullet, table row, code line) is its own text box because the
 * PPTX writer emits one paragraph per box; heights are estimated from
 * character counts, which is conservative enough that text never overflows.
 */

import { SLIDE_W_IN, SLIDE_H_IN, type Slide, type TextBox, type Rect, type Picture } from './pptx.ts'

export type DocBlock =
  | { kind: 'heading'; level: number; text: string }
  | { kind: 'para'; text: string }
  | { kind: 'bullet'; text: string; ordered?: number }
  | { kind: 'table'; rows: string[][] }
  | { kind: 'code'; text: string }
  | { kind: 'diagram'; source: string }

/** Markdown inline syntax → plain text (bold, italic, code, links, images). */
function inline(s: string): string {
  return s
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/\*\*([^*]+)\*\*/g, '$1')
    .replace(/__([^_]+)__/g, '$1')
    .replace(/(^|[^*])\*([^*\s][^*]*)\*/g, '$1$2')
    .replace(/`([^`]+)`/g, '$1')
    .trim()
}

const isTableRow = (l: string) => /^\s*\|.*\|\s*$/.test(l)
const isTableSeparator = (l: string) => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(l)
const cells = (l: string) => l.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(c => inline(c))

export function parseDocBlocks(md: string | null | undefined): DocBlock[] {
  if (!md) return []
  const lines = md.replace(/\r\n?/g, '\n').split('\n')
  const blocks: DocBlock[] = []
  let para: string[] = []
  const flush = () => {
    if (para.length) blocks.push({ kind: 'para', text: inline(para.join(' ')) })
    para = []
  }
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]
    const fence = /^\s*```\s*([\w-]*)/.exec(line)
    if (fence) {
      flush()
      const body: string[] = []
      for (i++; i < lines.length && !/^\s*```/.test(lines[i]); i++) body.push(lines[i])
      const text = body.join('\n').replace(/\s+$/, '')
      if (fence[1].toLowerCase() === 'mermaid') blocks.push({ kind: 'diagram', source: text.trim() })
      else if (text) blocks.push({ kind: 'code', text })
      continue
    }
    const heading = /^(#{1,6})\s+(.*?)\s*#*\s*$/.exec(line)
    if (heading) { flush(); blocks.push({ kind: 'heading', level: heading[1].length, text: inline(heading[2]) }); continue }
    if (isTableRow(line)) {
      flush()
      const rows: string[][] = []
      for (; i < lines.length && isTableRow(lines[i]); i++) if (!isTableSeparator(lines[i])) rows.push(cells(lines[i]))
      i--
      if (rows.length) blocks.push({ kind: 'table', rows })
      continue
    }
    const bullet = /^\s*[-*+]\s+(.*)$/.exec(line)
    if (bullet) { flush(); blocks.push({ kind: 'bullet', text: inline(bullet[1]) }); continue }
    const ordered = /^\s*(\d+)[.)]\s+(.*)$/.exec(line)
    if (ordered) { flush(); blocks.push({ kind: 'bullet', text: inline(ordered[2]), ordered: Number(ordered[1]) }); continue }
    if (/^\s*$/.test(line) || /^\s*([-*_])\s*\1\s*\1[\s\-*_]*$/.test(line)) { flush(); continue }
    para.push(line.replace(/^\s*>\s?/, '').trim())
  }
  flush()
  return blocks
}

/** Mermaid sources in document order, for the caller to render to PNG. */
export function mermaidSources(blocks: DocBlock[]): string[] {
  return blocks.flatMap(b => (b.kind === 'diagram' ? [b.source] : []))
}

export type DocSlideOptions = {
  theme: 'light' | 'dark'
  accent: string
  /** mermaid source → base64 PNG; a diagram without an entry gets a placeholder */
  diagrams?: Map<string, string>
}

function palette(theme: 'light' | 'dark') {
  return theme === 'dark'
    ? { bg: '#0f172a', fg: '#f8fafc', body: '#e2e8f0', muted: '#94a3b8', frame: '#1e293b', rule: '#334155' }
    : { bg: '#ffffff', fg: '#0f172a', body: '#1e293b', muted: '#64748b', frame: '#f1f5f9', rule: '#cbd5e1' }
}

const LEFT = 0.6
const WIDTH = SLIDE_W_IN - 2 * LEFT
const TOP = 1.15
const BOTTOM = SLIDE_H_IN - 0.45
const BODY = 14
const CODE = 11
const lineHeight = (pt: number) => (pt * 1.3) / 72
/** Conservative wrap estimate: proportional fonts average ~0.5em per char. */
function wrapLines(text: string, widthIn: number, pt: number, mono = false): number {
  const perLine = Math.max(8, Math.floor((widthIn * 72) / (pt * (mono ? 0.62 : 0.55))))
  return Math.max(1, text.split('\n').reduce((n, l) => n + Math.max(1, Math.ceil(l.length / perLine)), 0))
}

type Unit =
  | { kind: 'texts'; h: number; boxes: (y: number) => TextBox[]; rects?: (y: number) => Rect[] }
  | { kind: 'diagram'; source: string }

/** Read a PNG's IHDR size without decoding. */
function pngDims(b64: string): { w: number; h: number } | null {
  try {
    const bin = atob(b64.slice(0, 64))
    if (bin.charCodeAt(1) !== 0x50 || bin.length < 24) return null
    const u32 = (o: number) => ((bin.charCodeAt(o) << 24) | (bin.charCodeAt(o + 1) << 16) | (bin.charCodeAt(o + 2) << 8) | bin.charCodeAt(o + 3)) >>> 0
    return { w: u32(16), h: u32(20) }
  } catch { return null }
}

function b64ToBytes(b64: string): Uint8Array {
  const bin = atob(b64)
  const out = new Uint8Array(bin.length)
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i)
  return out
}

export function docSlides(blocks: DocBlock[], opts: DocSlideOptions): Slide[] {
  if (blocks.length === 0) return []
  const p = palette(opts.theme)
  const docTitle = blocks.find(b => b.kind === 'heading' && b.level === 1) as { text: string } | undefined

  // Group into sections: each h2 starts one. Content before the first h2
  // (after the h1) is an untitled lead section under the document title.
  type Section = { title: string; units: Unit[] }
  const sections: Section[] = []
  let current: Section | null = null
  const ensure = () => {
    if (!current) { current = { title: docTitle?.text || 'Documentation', units: [] }; sections.push(current) }
    return current
  }
  const textUnit = (text: string, pt: number, opt: { bold?: boolean; color?: string; indent?: number; mono?: boolean; gap?: number } = {}): Unit => {
    const indent = opt.indent ?? 0
    const w = WIDTH - indent
    const h = wrapLines(text, w, pt, opt.mono) * lineHeight(pt) + (opt.gap ?? 0.1)
    return {
      kind: 'texts', h,
      boxes: y => [{ x: LEFT + indent, y, w, h: h - (opt.gap ?? 0.1), runs: [{ text }], size: pt, bold: opt.bold, color: opt.color ?? p.body, ...(opt.mono ? { font: 'Courier New' } : {}) }],
    }
  }
  for (const b of blocks) {
    if (b.kind === 'heading') {
      if (b.level === 1) continue
      if (b.level === 2) { current = { title: b.text, units: [] }; sections.push(current); continue }
      ensure().units.push(textUnit(b.text, 16, { bold: true, color: p.fg, gap: 0.08 }))
    } else if (b.kind === 'para') {
      ensure().units.push(textUnit(b.text, BODY, { gap: 0.14 }))
    } else if (b.kind === 'bullet') {
      ensure().units.push(textUnit(`${b.ordered != null ? `${b.ordered}.` : '•'} ${b.text}`, BODY, { indent: 0.25, gap: 0.06 }))
    } else if (b.kind === 'code') {
      const sec = ensure()
      for (const l of b.text.split('\n')) sec.units.push(textUnit(l || ' ', CODE, { mono: true, indent: 0.25, gap: 0.0, color: p.body }))
      const last = sec.units[sec.units.length - 1]
      if (last.kind === 'texts') last.h += 0.12
    } else if (b.kind === 'table') {
      const sec = ensure()
      const cols = Math.max(...b.rows.map(r => r.length))
      // Two-column tables (the usual "name | description") get a narrow first
      // column; wider tables split evenly.
      const widths = cols === 2 ? [WIDTH * 0.3, WIDTH * 0.7] : Array.from({ length: cols }, () => WIDTH / cols)
      const xs = widths.map((_, i) => LEFT + widths.slice(0, i).reduce((a, c) => a + c, 0))
      b.rows.forEach((row, ri) => {
        const header = ri === 0
        const pt = header ? 12 : 12
        const lines = Math.max(...row.map((c, ci) => wrapLines(c, widths[ci] - 0.15, pt)))
        const h = lines * lineHeight(pt) + 0.14
        sec.units.push({
          kind: 'texts', h,
          rects: y => [{ x: LEFT, y: y + h - 0.02, w: WIDTH, h: 0.01, fill: p.rule }],
          boxes: y => row.map((c, ci) => ({ x: xs[ci], y: y + 0.04, w: widths[ci] - 0.15, h: h - 0.08, runs: [{ text: c }], size: pt, bold: header, color: header ? p.fg : p.body })),
        })
      })
      const last = sec.units[sec.units.length - 1]
      if (last.kind === 'texts') last.h += 0.12
    } else if (b.kind === 'diagram') {
      ensure().units.push({ kind: 'diagram', source: b.source })
    }
  }

  const slides: Slide[] = [{
    background: p.bg,
    rects: [{ x: 0, y: SLIDE_H_IN - 0.35, w: SLIDE_W_IN, h: 0.35, fill: opts.accent }],
    texts: [
      { x: 0.9, y: 2.6, w: 11.5, h: 1.0, runs: [{ text: 'Documentation' }], size: 36, bold: true, color: p.fg },
      ...(docTitle ? [{ x: 0.9, y: 3.6, w: 11.5, h: 0.8, runs: [{ text: docTitle.text }], size: 18, color: p.muted } as TextBox] : []),
    ],
  }]

  for (const sec of sections) {
    if (sec.units.length === 0) continue
    let slide: { texts: TextBox[]; rects: Rect[]; pictures: Picture[] } | null = null
    let y = TOP
    let page = 0
    const open = () => {
      slide = {
        texts: [{ x: LEFT, y: 0.35, w: WIDTH, h: 0.6, runs: [{ text: page === 0 ? sec.title : `${sec.title} (continued)` }], size: 22, bold: true, color: p.fg }],
        rects: [], pictures: [],
      }
      page++
      y = TOP
    }
    const close = () => {
      if (!slide) return
      const s: Slide = { background: p.bg, texts: slide.texts }
      if (slide.rects.length) s.rects = slide.rects
      if (slide.pictures.length) s.pictures = slide.pictures
      slides.push(s)
      slide = null
    }
    open()
    for (const u of sec.units) {
      const used = y > TOP
      if (u.kind === 'diagram') {
        // A diagram wants room: start a fresh slide unless most of it is free.
        if (used && BOTTOM - y < 3) { close(); open() }
        const box = { x: LEFT, y, w: WIDTH, h: BOTTOM - y }
        const png = opts.diagrams?.get(u.source)
        const dims = png ? pngDims(png) : null
        if (png && dims && dims.w > 0 && dims.h > 0) {
          const scale = Math.min(box.w / dims.w, box.h / dims.h)
          const w = dims.w * scale, h = dims.h * scale
          slide!.pictures.push({ x: box.x + (box.w - w) / 2, y: box.y, w, h, png: b64ToBytes(png) })
          y += h + 0.15
        } else {
          slide!.rects.push({ x: box.x, y, w: box.w, h: 1.1, fill: p.frame })
          slide!.texts.push({ x: box.x, y: y + 0.35, w: box.w, h: 0.4, runs: [{ text: 'Diagram not rendered — see the Documentation tab in the builder' }], size: 13, color: p.muted, align: 'ctr' })
          y += 1.25
        }
        continue
      }
      if (used && y + u.h > BOTTOM) { close(); open() }
      // A single unit taller than the whole area is clipped to it rather than
      // pushed off the slide.
      const h = Math.min(u.h, BOTTOM - y)
      for (const t of u.boxes(y)) slide!.texts.push({ ...t, h: Math.min(t.h, BOTTOM - t.y) })
      for (const r of u.rects?.(y) ?? []) if (r.y + r.h <= BOTTOM) slide!.rects.push(r)
      y += h
    }
    close()
  }
  return slides.length > 1 ? slides : []
}
