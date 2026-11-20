// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Deck export: turns a bulk page capture into a slide deck.
 *
 * Structure (Round 4 spec, decision 4):
 *   1. Title slide — project name, one-line description, version, date
 *   2. Flow slide — screen flow map PNG (optional, only when >1 route)
 *   3. One slide per route — label, full-bleed screenshot, path footer,
 *      speaker notes with path/version/transcript entries touching that page
 *   4. Documentation (optional) — the project's ARCHITECTURE.md, see deckDocs.ts
 *   5. Closing slide
 *
 * `buildDeckPptx` produces the .pptx bytes; `buildDeckHtml` produces a paged
 * HTML document with the same content that Electron prints to PDF.
 */

import { buildPptx, SLIDE_W_IN, SLIDE_H_IN, type Slide, type TextBox } from './pptx.ts'
import { docSlides, type DocBlock } from './deckDocs.ts'

export type DeckRoute = {
  route: string
  label: string
  component: string | null
  /** base64 PNG, null when the page failed to load */
  png: string | null
  error: string | null
}

export type DeckVersion = { version: number; message: string; files_modified?: string[] }

export type DeckOptions = {
  projectName: string
  description: string
  version: number | null
  /** hex accent color */
  accent: string
  theme: 'light' | 'dark'
  includeFlow: boolean
  /** base64 PNG of the flow map, when includeFlow */
  flowPng?: string | null
  includeNotes: boolean
  versions: DeckVersion[]
  date?: Date
  /** parsed Documentation to append before the closing slide */
  docs?: DocBlock[] | null
  /** mermaid source → base64 PNG for the documentation's diagrams */
  docDiagrams?: Map<string, string>
}

const PRODUCT = 'No-Code Frontend Builder'

export function base64ToBytes(b64: string): Uint8Array {
  const bin = atob(b64)
  const out = new Uint8Array(bin.length)
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i)
  return out
}

export function bytesToBase64(bytes: Uint8Array): string {
  let s = ''
  const chunk = 0x8000
  for (let i = 0; i < bytes.length; i += chunk) s += String.fromCharCode(...bytes.subarray(i, i + chunk))
  return btoa(s)
}

/** Width/height from a PNG's IHDR chunk. */
export function pngSize(bytes: Uint8Array): { w: number; h: number } | null {
  if (bytes.length < 24 || bytes[0] !== 0x89 || bytes[1] !== 0x50) return null
  const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength)
  return { w: dv.getUint32(16), h: dv.getUint32(20) }
}

/** Largest rect with the picture's aspect ratio that fits inside the box, centered. */
export function fitInBox(pic: { w: number; h: number }, box: { x: number; y: number; w: number; h: number }) {
  const scale = Math.min(box.w / pic.w, box.h / pic.h)
  const w = pic.w * scale
  const h = pic.h * scale
  return { x: box.x + (box.w - w) / 2, y: box.y + (box.h - h) / 2, w, h }
}

/** Transcript entries whose modified files plausibly belong to this route's component. */
export function notesForRoute(route: DeckRoute, versions: DeckVersion[]): string[] {
  if (!route.component) return []
  const needle = route.component.toLowerCase()
  return versions
    .filter(v => (v.files_modified ?? []).some(f => f.toLowerCase().includes(needle)))
    .map(v => `v${v.version} · ${v.message}`)
}

/** True for the router's catch-all, in either shape it reaches us: the parser
 *  emits `'/*'` (with the slash); react-router source and some callers use a
 *  bare `'*'`. A prefix splat like `'/files/*'` is NOT a catch-all. */
export function isCatchAll(routePath: string): boolean {
  return routePath === '*' || routePath === '/*'
}

/**
 * Routes that can be screenshotted.
 *
 * Parameterised paths (`/orders/:id`) and prefix splats (`/files/*`) need data
 * or a sub-path to mean anything, so they are skipped; redirects have no
 * screen. The catch-all is different: it renders a real page — the app's 404
 * — so it IS captured. Pass each result through `capturePath` to get the URL
 * to visit.
 */
export function capturableRoutes<T extends { path: string; redirect?: boolean; sample?: string | null }>(routes: T[]): T[] {
  return routes.filter(r => !r.redirect
    && (isCatchAll(r.path)
      || (r.path.startsWith('/') && !r.path.includes(':') && !r.path.includes('*'))
      // A parameterised route is visitable when the backend found a sample id
      // for it in the project's demo data (`/patients/:patientId` -> `/patients/pt-001`).
      || (r.path.includes(':') && !r.path.includes('*') && !!r.sample)))
}

/** Routes the user asked for that will NOT be visited, with the reason. */
export function skippedRoutes<T extends { path: string; redirect?: boolean; sample?: string | null }>(routes: T[]): T[] {
  const kept = new Set(capturableRoutes(routes))
  return routes.filter(r => !r.redirect && !kept.has(r))
}

export type CaptureTarget = { route: string; visit: string }

/** Each capturable route paired with the URL path the browser must visit. */
export function captureTargets<T extends { path: string; redirect?: boolean; sample?: string | null }>(routes: T[]): CaptureTarget[] {
  return capturableRoutes(routes).map(r => ({ route: r.path, visit: r.sample && r.path.includes(':') ? r.sample : capturePath(r.path) }))
}

/**
 * The bridge reports each result under the path it visited. Everything
 * downstream — the thumbnail index, the flow map, the deck's slide lookup —
 * is keyed by the route's own path, so re-key the results before use.
 */
export function remapCaptureResults<R extends { route: string }>(results: R[], targets: CaptureTarget[]): R[] {
  const byVisit = new Map(targets.map(t => [t.visit, t.route]))
  return results.map(r => ({ ...r, route: byVisit.get(r.route) ?? r.route }))
}

/**
 * The URL path to visit in order to render a route.
 *
 * Only the catch-all needs translating: both capture validators (the desktop
 * `CAPTURE_ROUTE_RE` and the backend `_ROUTE_RE`) require a leading slash, so
 * a bare `*` is rejected before a browser ever sees it. `/*` passes both and
 * matches `path="*"` in the router, because no concrete route claims it.
 *
 * Capture results come back keyed by the path that was requested, so any call
 * site that maps results back to routes has to look them up by this value —
 * not by the route's own `path`.
 */
export function capturePath(routePath: string): string {
  return isCatchAll(routePath) ? '/*' : routePath
}

export function safeFilename(name: string, version: number | null, ext: 'pptx' | 'pdf') {
  const base = (name || 'prototype').replace(/[^A-Za-z0-9._ -]/g, '-').replace(/\s+/g, ' ').trim().slice(0, 80) || 'prototype'
  return `${base}${version != null ? `-v${version}` : ''}.${ext}`
}

function palette(theme: 'light' | 'dark') {
  return theme === 'dark'
    ? { bg: '#0f172a', fg: '#f8fafc', muted: '#94a3b8', frame: '#1e293b' }
    : { bg: '#ffffff', fg: '#0f172a', muted: '#64748b', frame: '#e2e8f0' }
}

const dateLabel = (d: Date) => d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' })

export function composeSlides(opts: DeckOptions, routes: DeckRoute[]): Slide[] {
  const p = palette(opts.theme)
  const date = opts.date ?? new Date()
  const vLabel = opts.version != null ? `v${opts.version}` : ''
  const slides: Slide[] = []

  // 1. Title
  slides.push({
    background: p.bg,
    rects: [{ x: 0, y: SLIDE_H_IN - 0.35, w: SLIDE_W_IN, h: 0.35, fill: opts.accent }],
    texts: [
      { x: 0.9, y: 2.3, w: 11.5, h: 1.3, runs: [{ text: opts.projectName || 'Prototype' }], size: 44, bold: true, color: p.fg },
      ...(opts.description ? [{ x: 0.9, y: 3.7, w: 11.5, h: 1.2, runs: [{ text: opts.description }], size: 18, color: p.muted } as TextBox] : []),
      { x: 0.9, y: 6.2, w: 11.5, h: 0.5, runs: [{ text: [vLabel, dateLabel(date)].filter(Boolean).join(' · ') }], size: 14, color: p.muted },
    ],
    notes: opts.includeNotes ? `${opts.projectName}\n${opts.description}\nBuilt with ${PRODUCT} ${vLabel}`.trim() : undefined,
  })

  // 2. Flow
  if (opts.includeFlow && opts.flowPng && routes.length > 1) {
    const bytes = base64ToBytes(opts.flowPng)
    const size = pngSize(bytes) ?? { w: 16, h: 9 }
    const box = fitInBox(size, { x: 0.5, y: 1.05, w: SLIDE_W_IN - 1, h: SLIDE_H_IN - 1.5 })
    slides.push({
      background: p.bg,
      texts: [{ x: 0.5, y: 0.3, w: SLIDE_W_IN - 1, h: 0.6, runs: [{ text: 'Screen flow' }], size: 22, bold: true, color: p.fg }],
      pictures: [{ ...box, png: bytes }],
      notes: opts.includeNotes ? `Screen flow — ${routes.length} screens` : undefined,
    })
  }

  // 3. Routes
  for (const r of routes) {
    const notes = opts.includeNotes
      ? [`Route: ${r.route}`, vLabel ? `Version: ${vLabel}` : '', ...notesForRoute(r, opts.versions)].filter(Boolean).join('\n')
      : undefined
    const texts: TextBox[] = [
      { x: 0.5, y: 0.3, w: SLIDE_W_IN - 1, h: 0.6, runs: [{ text: r.label || r.route }], size: 22, bold: true, color: p.fg },
      { x: 0.5, y: SLIDE_H_IN - 0.45, w: SLIDE_W_IN - 1, h: 0.3, runs: [{ text: r.route }], size: 11, color: p.muted },
    ]
    if (r.png) {
      const bytes = base64ToBytes(r.png)
      const size = pngSize(bytes) ?? { w: 16, h: 9 }
      const box = fitInBox(size, { x: 0.5, y: 1.05, w: SLIDE_W_IN - 1, h: SLIDE_H_IN - 1.6 })
      slides.push({ background: p.bg, texts, pictures: [{ ...box, png: bytes }], notes })
    } else {
      texts.push({ x: 0.5, y: 3.3, w: SLIDE_W_IN - 1, h: 0.8, runs: [{ text: r.error || 'Page did not load' }], size: 18, align: 'ctr', color: p.muted })
      slides.push({ background: p.bg, rects: [{ x: 0.5, y: 1.05, w: SLIDE_W_IN - 1, h: SLIDE_H_IN - 1.6, fill: p.frame }], texts, notes })
    }
  }

  // 4. Documentation
  if (opts.docs?.length) slides.push(...docSlides(opts.docs, { theme: opts.theme, accent: opts.accent, diagrams: opts.docDiagrams }))

  // 5. Closing
  slides.push({
    background: p.bg,
    rects: [{ x: 0, y: 0, w: SLIDE_W_IN, h: 0.35, fill: opts.accent }],
    texts: [
      { x: 0.9, y: 3.0, w: 11.5, h: 0.8, runs: [{ text: `Built with ${PRODUCT}` }], size: 24, bold: true, color: p.fg, align: 'ctr' },
      { x: 0.9, y: 3.9, w: 11.5, h: 0.6, runs: [{ text: [vLabel, dateLabel(date)].filter(Boolean).join(' · ') }], size: 14, color: p.muted, align: 'ctr' },
      { x: 0.9, y: 4.6, w: 11.5, h: 0.6, runs: [{ text: 'Source, versions, and a handoff bundle are available from the builder.' }], size: 12, color: p.muted, align: 'ctr' },
    ],
  })
  return slides
}

export function buildDeckPptx(opts: DeckOptions, routes: DeckRoute[]): Uint8Array {
  return buildPptx({ title: opts.projectName || 'Prototype', author: PRODUCT, slides: composeSlides(opts, routes) })
}

const escHtml = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')

/** Paged HTML with one 13.333in × 7.5in page per slide, for Electron printToPDF. */
export function buildDeckHtml(opts: DeckOptions, routes: DeckRoute[]): string {
  const slides = composeSlides(opts, routes)
  const pages = slides.map(s => {
    const parts: string[] = []
    for (const r of s.rects ?? []) {
      parts.push(`<div class="abs" style="left:${r.x}in;top:${r.y}in;width:${r.w}in;height:${r.h}in;background:${r.fill}"></div>`)
    }
    for (const pic of s.pictures ?? []) {
      parts.push(`<img class="abs" style="left:${pic.x}in;top:${pic.y}in;width:${pic.w}in;height:${pic.h}in" src="data:image/png;base64,${bytesToBase64(pic.png)}" alt="">`)
    }
    for (const t of s.texts ?? []) {
      const align = t.align === 'ctr' ? 'center' : t.align === 'r' ? 'right' : 'left'
      const size = t.size ?? 18
      const text = t.runs.map(r => escHtml(r.text)).join('')
      parts.push(`<div class="abs" style="left:${t.x}in;top:${t.y}in;width:${t.w}in;height:${t.h}in;font-size:${size}pt;font-weight:${t.bold ? 700 : 400};${t.font ? `font-family:'${t.font.replace(/'/g, '')}',monospace;white-space:pre;` : ''}color:${t.color ?? '#222'};text-align:${align};line-height:1.2">${text}</div>`)
    }
    return `<section class="page" style="background:${s.background ?? '#fff'}">${parts.join('')}</section>`
  })
  return `<!doctype html><html><head><meta charset="utf-8"><title>${escHtml(opts.projectName)}</title><style>
@page { size: ${SLIDE_W_IN}in ${SLIDE_H_IN}in; margin: 0; }
html, body { margin: 0; padding: 0; }
body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; }
.page { position: relative; width: ${SLIDE_W_IN}in; height: ${SLIDE_H_IN}in; overflow: hidden; page-break-after: always; break-after: page; }
.page:last-child { page-break-after: auto; break-after: auto; }
.abs { position: absolute; box-sizing: border-box; overflow: hidden; }
img.abs { object-fit: contain; }
</style></head><body>${pages.join('')}</body></html>`
}
