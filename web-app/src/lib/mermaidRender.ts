// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import mermaid from 'mermaid'
import DOMPurify from 'dompurify'

// Mermaid is configured per scheme; the shared options are the same.
// Re-initialising is cheap and `render` reads the current config, so the
// Documentation tab re-renders when the builder theme flips. The deck export
// renders in the deck's own scheme through the same cache.
const SHARED = {
  startOnLoad: false,
  // SVG text labels instead of <foreignObject> HTML: DOMPurify's default SVG
  // profile then keeps every label (foreignObject contents would be dropped),
  // and the offscreen PNG render does not depend on HTML-in-SVG support.
  htmlLabels: false,
  flowchart: { curve: 'basis' as const, padding: 20, htmlLabels: false },
  fontFamily: 'ui-sans-serif, system-ui, sans-serif',
}
const THEMES = {
  dark: {
    theme: 'dark' as const,
    themeVariables: {
      primaryColor: '#7c3aed', primaryTextColor: '#f5f5f5', primaryBorderColor: '#a78bfa', lineColor: '#a78bfa',
      secondaryColor: '#1e1b4b', tertiaryColor: '#1a1a2e', background: '#0a0a0a', mainBkg: '#1a1a2e',
      nodeBorder: '#a78bfa', clusterBkg: '#1a1a2e', titleColor: '#f5f5f5', edgeLabelBackground: '#1a1a2e',
    },
  },
  light: {
    theme: 'base' as const,
    themeVariables: {
      primaryColor: '#ede9fe', primaryTextColor: '#1e1b4b', primaryBorderColor: '#7c3aed', lineColor: '#6d28d9',
      secondaryColor: '#f5f3ff', tertiaryColor: '#f7f7f8', background: '#ffffff', mainBkg: '#f5f3ff',
      nodeBorder: '#7c3aed', clusterBkg: '#f5f3ff', titleColor: '#111114', edgeLabelBackground: '#ffffff',
    },
  },
}
let configured: 'dark' | 'light' | null = null
export function configureMermaid(theme: 'dark' | 'light') {
  if (configured === theme) return
  configured = theme
  mermaid.initialize({ ...SHARED, ...THEMES[theme] })
}

let renderId = 0

/** Natural pixel size of a Mermaid SVG, from its viewBox. */
export function svgViewBoxSize(svg: string): { width: number; height: number } | null {
  const m = /viewBox="\s*[-\d.]+[\s,]+[-\d.]+[\s,]+([\d.]+)[\s,]+([\d.]+)\s*"/.exec(svg)
  if (!m) return null
  const width = Number(m[1]), height = Number(m[2])
  return width > 0 && height > 0 ? { width, height } : null
}

type RenderImage = (html: string, options: { width: number; height: number }) => Promise<{ success: boolean; data?: string; error?: string }>

/**
 * Render each mermaid source to a PNG (base64) in the given scheme, via the
 * desktop app's offscreen render-image window. A diagram that fails to parse
 * or render is left out, and the deck shows a placeholder for it. The
 * previous builder scheme is restored afterwards so the Documentation tab is
 * not left in the deck's scheme.
 */
export async function renderMermaidPngs(sources: string[], theme: 'dark' | 'light', renderImage: RenderImage | undefined, restoreTheme: 'dark' | 'light'): Promise<Map<string, string>> {
  const out = new Map<string, string>()
  if (!renderImage || sources.length === 0) return out
  try {
    configureMermaid(theme)
    for (const source of sources) {
      if (out.has(source)) continue
      try {
        const { svg } = await mermaid.render(`deck-mermaid-${renderId++}`, source)
        const size = svgViewBoxSize(svg)
        if (!size) continue
        // 2x for a crisp picture on a full-width slide, within the IPC's limits.
        const scale = Math.min(2, 8000 / size.width, 8000 / size.height)
        const width = Math.max(100, Math.round(size.width * scale))
        const height = Math.max(100, Math.round(size.height * scale))
        const fragment = DOMPurify.sanitize(svg, {
          USE_PROFILES: { svg: true, svgFilters: true }, RETURN_DOM_FRAGMENT: true,
        })
        // DOMPurify returns null when it cannot sanitize; skip the diagram.
        const root = fragment?.firstElementChild
        if (root?.localName !== 'svg') continue
        // A hidden Windows window can have a smaller content area than requested.
        // Fit the whole viewBox to that area instead of capturing a scrollable SVG.
        root.removeAttribute('style')
        root.setAttribute('width', '100%')
        root.setAttribute('height', '100%')
        root.setAttribute('preserveAspectRatio', 'xMidYMid meet')
        // The deck's slide background, so the picture blends into the slide
        // instead of carrying the render window's default white.
        const bg = theme === 'dark' ? '#0f172a' : '#ffffff'
        const html = `<!doctype html><html><head><meta charset="utf-8"><style>html,body{margin:0;width:100%;height:100%;background:${bg}}body>svg{display:block}</style></head><body>${root.outerHTML}</body></html>`
        const res = await renderImage(html, { width, height })
        if (res.success && res.data) out.set(source, res.data)
      } catch {
        // Unparseable diagram: placeholder in the deck.
      }
    }
  } finally {
    configureMermaid(restoreTheme)
  }
  return out
}
