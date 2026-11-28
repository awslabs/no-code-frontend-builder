// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Screen flow map layout.
 *
 * Layered left-to-right layout computed in-house (no dagre/elk): routes are
 * placed in columns by BFS depth from the root, unreachable routes go in a
 * final column. The same layout feeds the interactive @xyflow/react canvas and
 * the self-contained SVG used for PNG export.
 */

import { api } from './api.ts'

export type FlowRoute = { path: string; component: string | null; label: string }
export type FlowEdge = { from: string; to: string; label: string }
export type NavigationMap = { routes: FlowRoute[]; edges: FlowEdge[]; unresolved: number; thumbnails: Record<string, string> }

export const NODE_W = 220
export const NODE_H = 170
export const THUMB_H = 124
const COL_GAP = 120
const ROW_GAP = 40
const SVG_PAD = 40
const SVG_TITLE_H = 48
const RETURN_BEND = 60

export type LayoutNode = FlowRoute & { x: number; y: number; depth: number }
export type Layout = { nodes: LayoutNode[]; edges: FlowEdge[]; width: number; height: number }

export function layoutFlow(routes: FlowRoute[], edges: FlowEdge[]): Layout {
  const paths = new Set(routes.map(r => r.path))
  const valid = edges.filter(e => paths.has(e.from) && paths.has(e.to) && e.from !== e.to)
  const out = new Map<string, string[]>()
  for (const e of valid) out.set(e.from, [...(out.get(e.from) ?? []), e.to])

  const root = paths.has('/') ? '/' : routes[0]?.path
  const depth = new Map<string, number>()
  if (root) {
    depth.set(root, 0)
    const queue = [root]
    while (queue.length) {
      const cur = queue.shift()!
      for (const next of out.get(cur) ?? []) {
        if (!depth.has(next)) { depth.set(next, depth.get(cur)! + 1); queue.push(next) }
      }
    }
  }
  const maxDepth = Math.max(0, ...depth.values())
  const unreachableCol = depth.size < routes.length ? maxDepth + 1 : maxDepth
  const columns = new Map<number, FlowRoute[]>()
  for (const r of routes) {
    const d = depth.get(r.path) ?? unreachableCol
    columns.set(d, [...(columns.get(d) ?? []), r])
  }
  const colCount = Math.max(1, ...Array.from(columns.keys()).map(k => k + 1))
  const tallest = Math.max(1, ...Array.from(columns.values()).map(c => c.length))
  const height = tallest * NODE_H + (tallest - 1) * ROW_GAP
  const nodes: LayoutNode[] = []
  for (const [d, col] of columns) {
    const colHeight = col.length * NODE_H + (col.length - 1) * ROW_GAP
    const offset = (height - colHeight) / 2
    col.forEach((r, i) => nodes.push({ ...r, depth: d, x: d * (NODE_W + COL_GAP), y: offset + i * (NODE_H + ROW_GAP) }))
  }
  nodes.sort((a, b) => a.depth - b.depth || a.y - b.y)
  return { nodes, edges: valid, width: colCount * NODE_W + (colCount - 1) * COL_GAP, height }
}

const esc = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')

/**
 * Self-contained SVG of the flow map (thumbnails as data URLs) for PNG export.
 * `thumbs` maps route path → data URL.
 */
export function flowToSvg(layout: Layout, thumbs: Record<string, string>, opts: { dark?: boolean; title?: string } = {}): string {
  const pad = SVG_PAD
  const titleH = opts.title ? SVG_TITLE_H : 0
  const { width: W, height: H } = svgSize(layout, !!opts.title)
  const bg = opts.dark ? '#0f172a' : '#ffffff'
  const fg = opts.dark ? '#f8fafc' : '#0f172a'
  const muted = opts.dark ? '#94a3b8' : '#64748b'
  const card = opts.dark ? '#1e293b' : '#f8fafc'
  const border = opts.dark ? '#334155' : '#e2e8f0'
  const accent = '#8b5cf6'
  const byPath = new Map(layout.nodes.map(n => [n.path, n]))
  const parts: string[] = []
  parts.push(`<defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" orient="auto-start-reverse"><path d="M 0 0 L 10 5 L 0 10 z" fill="${accent}"/></marker></defs>`)
  parts.push(`<rect width="${W}" height="${H}" fill="${bg}"/>`)
  if (opts.title) parts.push(`<text x="${pad}" y="${pad}" font-size="22" font-weight="700" fill="${fg}" font-family="-apple-system, Segoe UI, Roboto, Helvetica, Arial, sans-serif">${esc(opts.title)}</text>`)
  const oy = pad + titleH
  for (const e of layout.edges) {
    const a = byPath.get(e.from)!, b = byPath.get(e.to)!
    const x1 = pad + a.x + NODE_W, y1 = oy + a.y + NODE_H / 2
    const x2 = pad + b.x, y2 = oy + b.y + NODE_H / 2
    const backwards = x2 <= x1
    const d = backwards
      ? `M ${x1 - NODE_W} ${y1 + NODE_H / 2} C ${x1 - NODE_W} ${y1 + NODE_H / 2 + RETURN_BEND}, ${x2 + NODE_W} ${y2 + NODE_H / 2 + RETURN_BEND}, ${x2 + NODE_W} ${y2 + NODE_H / 2}`
      : `M ${x1} ${y1} C ${x1 + COL_GAP / 2} ${y1}, ${x2 - COL_GAP / 2} ${y2}, ${x2} ${y2}`
    parts.push(`<path d="${d}" fill="none" stroke="${accent}" stroke-width="2" opacity="0.8" marker-end="url(#arrow)"/>`)
    if (e.label) {
      const mx = (x1 + x2) / 2
      const my = (y1 + y2) / 2 + (backwards ? NODE_H / 2 + RETURN_BEND : -8)
      parts.push(`<text x="${mx}" y="${my}" font-size="11" fill="${muted}" text-anchor="middle" font-family="-apple-system, Segoe UI, Roboto, Helvetica, Arial, sans-serif">${esc(e.label.slice(0, 28))}</text>`)
    }
  }
  for (const n of layout.nodes) {
    const x = pad + n.x, y = oy + n.y
    parts.push(`<rect x="${x}" y="${y}" width="${NODE_W}" height="${NODE_H}" rx="10" fill="${card}" stroke="${border}"/>`)
    const thumb = thumbs[n.path]
    if (thumb) {
      parts.push(`<image href="${thumb}" x="${x + 8}" y="${y + 8}" width="${NODE_W - 16}" height="${THUMB_H}" preserveAspectRatio="xMidYMin slice" clip-path="inset(0 round 6px)"/>`)
    } else {
      parts.push(`<rect x="${x + 8}" y="${y + 8}" width="${NODE_W - 16}" height="${THUMB_H}" rx="6" fill="${border}" opacity="0.6"/>`)
      parts.push(`<text x="${x + NODE_W / 2}" y="${y + 8 + THUMB_H / 2 + 4}" font-size="11" fill="${muted}" text-anchor="middle" font-family="-apple-system, Segoe UI, Roboto, Helvetica, Arial, sans-serif">No capture yet</text>`)
    }
    parts.push(`<text x="${x + 12}" y="${y + THUMB_H + 30}" font-size="13" font-weight="600" fill="${fg}" font-family="-apple-system, Segoe UI, Roboto, Helvetica, Arial, sans-serif">${esc(n.label.slice(0, 26))}</text>`)
    parts.push(`<text x="${x + 12}" y="${y + THUMB_H + 46}" font-size="10" fill="${muted}" font-family="ui-monospace, Menlo, monospace">${esc(n.path.slice(0, 34))}</text>`)
  }
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}">${parts.join('')}</svg>`
}

export function svgToHtml(svg: string): string {
  return `<!doctype html><html><head><meta charset="utf-8"><style>html,body{margin:0;width:100%;height:100%;background:transparent}body>svg{display:block;width:100%;height:100%}</style></head><body>${svg}</body></html>`
}

/** Pixel size of the SVG produced by flowToSvg for a layout. */
export function svgSize(layout: Layout, withTitle: boolean) {
  const byPath = new Map(layout.nodes.map(n => [n.path, n]))
  let bottom = layout.height
  for (const e of layout.edges) {
    const a = byPath.get(e.from)!, b = byPath.get(e.to)!
    // A return curve and its label can extend below the last row of cards.
    if (b.x <= a.x + NODE_W) bottom = Math.max(bottom, Math.max(a.y, b.y) + NODE_H + RETURN_BEND)
  }
  return { width: layout.width + 2 * SVG_PAD, height: bottom + 2 * SVG_PAD + (withTitle ? SVG_TITLE_H : 0) }
}

async function toDataUrl(apiUrl: string, projectId: string, file: string): Promise<string | null> {
  try {
    const r = await api.screenshots.file(apiUrl, projectId, file)
    if (!r.ok) return null
    const blob = await r.blob()
    return await new Promise(res => { const fr = new FileReader(); fr.onload = () => res(String(fr.result)); fr.onerror = () => res(null); fr.readAsDataURL(blob) })
  } catch { return null }
}

/**
 * Build a PNG (base64, no data: prefix) of the flow map via the desktop's
 * hidden render window. Returns null outside Electron or when there is
 * nothing to draw.
 */
export async function renderFlowMapPng(apiUrl: string, projectId: string, map: NavigationMap, title?: string, theme: 'light' | 'dark' = 'light'): Promise<string | null> {
  const bridge = window.noCodeFrontendBuilder
  if (!bridge?.renderImage || map.routes.length === 0) return null
  const layout = layoutFlow(map.routes, map.edges)
  const thumbs: Record<string, string> = {}
  await Promise.all(Object.entries(map.thumbnails).map(async ([route, file]) => {
    const d = await toDataUrl(apiUrl, projectId, file)
    if (d) thumbs[route] = d
  }))
  const svg = flowToSvg(layout, thumbs, { dark: theme === 'dark', title })
  const { width, height } = svgSize(layout, !!title)
  const res = await bridge.renderImage(svgToHtml(svg), { width: Math.min(8000, width), height: Math.min(8000, height) })
  return res.success && res.data ? res.data : null
}
