// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useState } from 'react'
import { Loader2, Palette } from 'lucide-react'
import { COMPONENT_LIB_LABELS } from '@/lib/settings'
import { fetchStarters, svgDataUrl, type StarterSummary } from '@/lib/starters'

interface StarterGalleryProps {
  apiUrl: string
  /** Called with the summary; the parent fetches the full record and fills the form. */
  onSelect: (starter: StarterSummary) => void
  selectedId?: string | null
  disabled?: boolean
}

/**
 * "Start from an example": a row of curated briefs. Selecting one only fills
 * the Describe form (prompt, library and optional design system, which brings
 * the color mode); nothing builds until the user presses Build. A card's color
 * mode tag is its design system's.
 */
export function StarterGallery({ apiUrl, onSelect, selectedId, disabled }: StarterGalleryProps) {
  const [starters, setStarters] = useState<StarterSummary[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busyId, setBusyId] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    fetchStarters(apiUrl)
      .then(list => { if (!cancelled) setStarters(list) })
      .catch(e => { if (!cancelled) setError(String(e)) })
    return () => { cancelled = true }
  }, [apiUrl])

  if (error) return null  // the gallery is optional; the form still works
  if (starters === null) {
    return (
      <div className="flex items-center gap-2 text-[12px] text-fg-40 h-8" data-tour="starters">
        <Loader2 className="w-3.5 h-3.5 animate-spin" /> Loading examples…
      </div>
    )
  }
  if (starters.length === 0) return null

  return (
    <div data-tour="starters" className="flex-shrink-0">
      <div className="flex items-center justify-between mb-2">
        <span className="text-[12px] uppercase tracking-wider text-fg-40 font-medium">Start from an example</span>
        <span className="text-[11px] text-fg-30">Fills the form — nothing builds until you click Build</span>
      </div>
      <div className="flex gap-3 overflow-x-auto pb-2 -mx-1 px-1 snap-x" role="list">
        {starters.map(s => {
          const selected = selectedId === s.id
          return (
            <button
              key={s.id}
              role="listitem"
              disabled={disabled || busyId !== null}
              onClick={async () => {
                setBusyId(s.id)
                try { await onSelect(s) } finally { setBusyId(null) }
              }}
              className={`group snap-start flex-shrink-0 w-[188px] text-left rounded-xl border transition-all duration-200 overflow-hidden ${
                selected
                  ? 'border-violet-400/50 bg-violet-500/10 shadow-lg shadow-violet-500/10'
                  : 'border-line-2 bg-surface-1 hover:bg-surface-2 hover:border-line-3'
              } disabled:opacity-60`}
              title={`${s.title} — ${s.tagline}`}
              aria-pressed={selected}
            >
              <div className="relative h-[92px] bg-surface-3">
                {s.thumbnail_svg ? (
                  <img src={svgDataUrl(s.thumbnail_svg)} alt="" className="w-full h-full object-cover" draggable={false} />
                ) : (
                  <div className="w-full h-full flex items-center justify-center text-fg-20"><Palette className="w-6 h-6" /></div>
                )}
                {busyId === s.id && (
                  <div className="absolute inset-0 bg-scrim flex items-center justify-center">
                    <Loader2 className="w-4 h-4 animate-spin text-fg" />
                  </div>
                )}
              </div>
              <div className="p-2.5">
                <div className="text-[13px] font-medium text-fg-90 truncate">{s.title}</div>
                <div className="text-[11px] text-fg-50 leading-snug line-clamp-2 mt-0.5 min-h-[28px]">{s.tagline}</div>
                <div className="mt-1.5 flex items-center gap-1.5 text-[10px] text-fg-40">
                  <span className="px-1.5 py-0.5 rounded bg-surface-2">{COMPONENT_LIB_LABELS[s.component_lib] ?? s.component_lib}</span>
                  {s.theme_mode && <span className="px-1.5 py-0.5 rounded bg-surface-2 capitalize">{s.theme_mode}</span>}
                  {s.has_design_system && <span className="px-1.5 py-0.5 rounded bg-violet-500/15 text-violet-200/80">Design system</span>}
                </div>
              </div>
            </button>
          )
        })}
      </div>
    </div>
  )
}
