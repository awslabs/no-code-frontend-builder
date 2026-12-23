// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useRef, useState } from 'react'
import mermaid from 'mermaid'
import { configureMermaid as configure } from '@/lib/mermaidRender'
import DOMPurify from 'dompurify'
import { useBuilderTheme } from '@/hooks/useBuilderTheme'

let idCounter = 0

export function MermaidDiagram({ chart }: { chart: string }) {
  const containerRef = useRef<HTMLDivElement>(null)
  const [svg, setSvg] = useState<string>('')
  const [error, setError] = useState<string | null>(null)
  const idRef = useRef(`mermaid-${Date.now()}-${idCounter++}`)
  const builderTheme = useBuilderTheme()

  useEffect(() => {
    if (!chart.trim()) return
    let cancelled = false

    const render = async () => {
      try {
        configure(builderTheme)
        const { svg: rendered } = await mermaid.render(idRef.current, chart.trim())
        if (!cancelled) {
          setSvg(rendered)
          setError(null)
        }
      } catch (e) {
        if (!cancelled) {
          setError(e instanceof Error ? e.message : 'Failed to render diagram')
          // Clean up any leftover error element mermaid may have injected
          const errEl = document.getElementById('d' + idRef.current)
          errEl?.remove()
        }
      }
    }

    render()
    return () => { cancelled = true }
  }, [chart, builderTheme])

  // Mount the diagram without innerHTML: Mermaid's output is passed through
  // DOMPurify (SVG + HTML profiles; scripts, event handlers and foreign URLs
  // are dropped) and the resulting fragment replaces the container's children.
  useEffect(() => {
    const host = containerRef.current
    if (!host) return
    if (!svg) { host.replaceChildren(); return }
    const fragment = DOMPurify.sanitize(svg, {
      USE_PROFILES: { html: true, svg: true, svgFilters: true },
      RETURN_DOM_FRAGMENT: true,
    })
    // DOMPurify returns null when it cannot sanitize; show nothing then.
    if (fragment) host.replaceChildren(fragment)
    else host.replaceChildren()
  }, [svg, error])

  if (error) {
    return (
      <div className="my-6 p-4 bg-surface-3 rounded-xl border border-line-2 overflow-x-auto">
        <pre className="font-mono text-[13px] leading-[1.3] text-cyan-300/90 whitespace-pre">{chart}</pre>
      </div>
    )
  }

  return (
    <div
      ref={containerRef}
      className="my-6 flex justify-center p-4 bg-surface-3 rounded-xl border border-line-2 overflow-x-auto [&_svg]:max-w-full"
    />
  )
}
