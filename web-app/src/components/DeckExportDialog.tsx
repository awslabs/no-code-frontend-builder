// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useRef, useState } from 'react'
import { Presentation, FileText, Loader2, FolderOpen, CheckCircle2, AlertTriangle } from 'lucide-react'
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog'
import { buildDeckPptx, buildDeckHtml, bytesToBase64, safeFilename, capturableRoutes, captureTargets, remapCaptureResults, skippedRoutes, type DeckRoute, type DeckVersion } from '@/lib/deck'
import { ApiError, api, errorMessage } from '@/lib/api'
import { parseDocBlocks, mermaidSources } from '@/lib/deckDocs'
import { renderMermaidPngs } from '@/lib/mermaidRender'
import { useBuilderTheme } from '@/hooks/useBuilderTheme'

export type CaptureResult = { route: string; png: string | null; error: string | null; errors: { kind: string; message: string; source: string; line: number | null }[] }
export type CaptureRequest = { devUrl: string; routes: string[]; width: number; height: number; theme?: 'light' | 'dark' | null }

type NavRoute = { path: string; component: string | null; label: string; redirect?: boolean; sample?: string | null }

type Props = {
  apiUrl: string
  projectId: string
  projectName: string
  description: string
  version: number | null
  accent: string
  /** Project theme setting; the fallback default when the preview has not reported its scheme. */
  themeMode: string
  /** The scheme the preview is showing (override, else what it reported); the default appearance. */
  previewScheme?: 'light' | 'dark' | null
  navRoutes: NavRoute[]
  /** Route discovery state owned by the caller; the dialog refreshes on open. */
  navRoutesState: 'idle' | 'loading' | 'ready' | 'error'
  refreshRoutes: () => Promise<unknown>
  previewUrl: string
  versions: DeckVersion[]
  /** Fetch a PNG (base64) of the flow map in the deck's scheme, or null when unavailable. */
  renderFlowPng?: (theme: 'light' | 'dark') => Promise<string | null>
  /** Called with the capture results so the caller can persist screenshots / surface errors. */
  onCaptured: (results: CaptureResult[]) => Promise<void>
  onLog: (type: 'complete' | 'error' | 'info', content: string) => void
  onClose: () => void
}

const DEVICES = {
  desktop: { label: 'Desktop', width: 1440, height: 900 },
  phone: { label: 'Phone', width: 390, height: 844 },
} as const

export function DeckExportDialog({
  apiUrl, projectId, projectName, description, version, accent, themeMode, previewScheme, navRoutes, navRoutesState, refreshRoutes, previewUrl, versions,
  renderFlowPng, onCaptured, onLog, onClose,
}: Props) {
  const [format, setFormat] = useState<'pptx' | 'pdf'>('pptx')
  const [device, setDevice] = useState<keyof typeof DEVICES>('desktop')
  // Default to what the preview is showing, so the deck matches it; the user
  // can still pick the other scheme (the capture window forces it).
  const [theme, setTheme] = useState<'light' | 'dark'>(previewScheme ?? (themeMode === 'dark' ? 'dark' : 'light'))
  const [includeFlow, setIncludeFlow] = useState(true)
  const [includeNotes, setIncludeNotes] = useState(true)
  // The project's Documentation (ARCHITECTURE.md), appended before the closing
  // slide. null = none generated yet, undefined = still loading.
  const [documentation, setDocumentation] = useState<string | null | undefined>(undefined)
  const [includeDocs, setIncludeDocs] = useState(true)
  const builderTheme = useBuilderTheme()
  // PDF has nowhere to put speaker notes; the option is PowerPoint-only.
  const notesApply = format === 'pptx'
  const [progress, setProgress] = useState<{ index: number; total: number; route: string } | null>(null)
  const [phase, setPhase] = useState<'idle' | 'capturing' | 'building' | 'saving' | 'done' | 'error'>('idle')
  const [result, setResult] = useState<{ filename: string; path: string; bytes: number } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const cancelled = useRef(false)

  const routes = capturableRoutes(navRoutes)
  const skipped = skippedRoutes(navRoutes)
  const bridge = window.noCodeFrontendBuilder
  const available = !!bridge?.captureRoutes

  useEffect(() => {
    if (!bridge?.onCaptureProgress) return
    return bridge.onCaptureProgress(p => setProgress(p))
  }, [bridge])

  // Opening the dialog IS the scan: refresh the route list so the page count
  // reflects the project as it is now, not as it was when it was opened.
  useEffect(() => { void refreshRoutes() }, []) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    let alive = true
    api.architecture.get(apiUrl, projectId)
      .then(r => { if (alive) setDocumentation(r.ok && r.data.content?.trim() ? r.data.content : null) })
      .catch(() => { if (alive) setDocumentation(null) })
    return () => { alive = false }
  }, [apiUrl, projectId])
  const hasDocs = typeof documentation === 'string'

  const discovering = navRoutesState === 'loading' || navRoutesState === 'idle'
  const discoveryFailed = navRoutesState === 'error'

  const run = async () => {
    if (!bridge?.captureRoutes || routes.length === 0) return
    cancelled.current = false
    setError(null); setResult(null); setProgress(null)
    setPhase('capturing')
    try {
      const devUrl = new URL(previewUrl).origin
      const { width, height } = DEVICES[device]
      const targets = captureTargets(routes)
      const res = await bridge.captureRoutes({ devUrl, routes: targets.map(t => t.visit), width, height, theme })
      if (!res.success) throw new Error(res.error || 'Capture failed')
      if (res.cancelled || cancelled.current) { setPhase('idle'); setProgress(null); onLog('info', 'Deck export cancelled'); return }
      // Re-key by route path: a parameterised route was visited at its sample
      // URL, and the catch-all at '/*'; everything downstream wants the route.
      const results = remapCaptureResults(res.results, targets)
      setPhase('building')
      await onCaptured(results)
      const byRoute = new Map(results.map(r => [r.route, r]))
      const deckRoutes: DeckRoute[] = routes.map(r => {
        // remapCaptureResults re-keyed every result by route path, so this
        // lookup is by the route itself even where a different URL was visited.
        const c = byRoute.get(r.path)
        return { route: r.path, label: r.label, component: r.component, png: c?.png ?? null, error: c?.error ?? 'Not captured' }
      })
      let flowPng: string | null = null
      if (includeFlow && routes.length > 1 && renderFlowPng) {
        try { flowPng = await renderFlowPng(theme) } catch { flowPng = null }
      }
      const docs = includeDocs && hasDocs ? parseDocBlocks(documentation) : null
      const docDiagrams = docs ? await renderMermaidPngs(mermaidSources(docs), theme, bridge.renderImage, builderTheme) : undefined
      const opts = { projectName, description, version, accent, theme, includeFlow, flowPng, includeNotes: notesApply && includeNotes, versions, docs, docDiagrams }
      const filename = safeFilename(projectName, version, format)
      let data: string
      if (format === 'pptx') {
        data = bytesToBase64(buildDeckPptx(opts, deckRoutes))
      } else {
        if (!bridge.renderPDF) throw new Error('PDF rendering is only available in the desktop app')
        const pdf = await bridge.renderPDF(buildDeckHtml(opts, deckRoutes), { landscape: true })
        if (!pdf.success || !pdf.data) throw new Error(pdf.error || 'PDF rendering failed')
        data = pdf.data
      }

      setPhase('saving')
      const r = await api.exports.save(apiUrl, projectId, filename, data)
      const d = r.data
      if (!r.ok) throw new ApiError(errorMessage(d, `Save failed (${r.status})`), r.status, d)
      setResult({ filename: d.filename, path: d.path, bytes: d.bytes })
      setPhase('done')
      onLog('complete', `📑 Exported ${d.filename} (${routes.length} screens)`)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
      setPhase('error')
      onLog('error', `Deck export failed: ${e instanceof Error ? e.message : String(e)}`)
    }
  }

  const cancel = () => { cancelled.current = true; bridge?.cancelCapture?.() }
  const busy = phase === 'capturing' || phase === 'building' || phase === 'saving'

  return (
    // The shared Radix dialog gives this the same contract as every other
    // dialog in the app: role="dialog", a label, focus trap, Escape to close,
    // and focus returned to the opener. Closing is refused while a capture or
    // build is in flight so a stray Escape cannot abandon a half-written deck.
    <Dialog open onOpenChange={open => { if (!open && !busy) onClose() }}>
      <DialogContent
        showCloseButton={!busy}
        className="w-[520px] max-w-[520px] p-0 gap-0 bg-elevated border-line-2 rounded-2xl shadow-2xl overflow-hidden z-[90]"
        overlayClassName="z-[90] bg-scrim backdrop-blur-sm"
      >
        <div className="flex items-center justify-between px-5 py-4 border-b border-line-2">
          <div className="flex items-center gap-2">
            <Presentation className="w-4 h-4 text-violet-400" aria-hidden="true" />
            <DialogTitle className="text-sm font-semibold text-fg">Export deck</DialogTitle>
          </div>
        </div>
        <DialogDescription className="sr-only">Capture every page of the running preview and build a slide deck.</DialogDescription>

        {!available && (
          <div className="px-5 py-6 text-sm text-fg-60">Deck export needs the desktop app: it uses a hidden window to visit every page of the preview.</div>
        )}

        {available && phase !== 'done' && (
          <div className="px-5 py-4 space-y-4 text-sm">
            {discovering ? (
              <p className="text-fg-50 text-xs flex items-center gap-2" role="status"><Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" /> Finding the pages of the running preview…</p>
            ) : discoveryFailed ? (
              <p className="text-amber-300/90 text-xs flex items-start gap-2" role="alert">
                <AlertTriangle className="w-3.5 h-3.5 mt-0.5 shrink-0" aria-hidden="true" />
                <span>Couldn't find any pages in this project — the route scan failed. Make sure the preview is running, then{' '}
                  <button type="button" onClick={() => void refreshRoutes()} className="underline underline-offset-2 hover:text-amber-200">Try again</button>.
                </span>
              </p>
            ) : (
              <p className="text-fg-50 text-xs">
                Visits {routes.length} page{routes.length === 1 ? '' : 's'} of the running preview, captures each one, and builds a deck with a title slide{routes.length > 1 && includeFlow ? ', a screen-flow slide' : ''}, one slide per screen{includeDocs && hasDocs ? ', the project documentation' : ''}, and a closing slide.
                {skipped.length > 0 && <> {skipped.length} dynamic route{skipped.length === 1 ? '' : 's'} skipped — no sample id in the project's data: <code>{skipped.map(r => r.path).join(', ')}</code>.</>}
              </p>
            )}

            <div className="grid grid-cols-2 gap-3">
              <Field label="Format">
                <Seg value={format} onChange={v => setFormat(v as 'pptx' | 'pdf')} options={[{ v: 'pptx', l: 'PowerPoint (.pptx)' }, { v: 'pdf', l: 'PDF' }]} disabled={busy} />
              </Field>
              <Field label="Device">
                <Seg value={device} onChange={v => setDevice(v as keyof typeof DEVICES)} options={Object.entries(DEVICES).map(([v, d]) => ({ v, l: d.label }))} disabled={busy} />
              </Field>
              <Field label="Appearance">
                <Seg value={theme} onChange={v => setTheme(v as 'light' | 'dark')} options={[{ v: 'light', l: 'Light' }, { v: 'dark', l: 'Dark' }]} disabled={busy} />
              </Field>
              <Field label="Include">
                <label className="flex items-center gap-2 text-fg-70 text-xs"><input type="checkbox" checked={includeFlow} onChange={e => setIncludeFlow(e.target.checked)} disabled={busy || routes.length < 2} /> Screen flow slide</label>
                <label className={`flex items-center gap-2 text-xs mt-1 ${notesApply ? 'text-fg-70' : 'text-fg-40'}`} title={notesApply ? undefined : 'PDF has no speaker notes — PowerPoint only'}>
                  <input type="checkbox" checked={notesApply && includeNotes} onChange={e => setIncludeNotes(e.target.checked)} disabled={busy || !notesApply} /> Speaker notes{!notesApply && ' (PowerPoint only)'}
                </label>
                <label className={`flex items-center gap-2 text-xs mt-1 ${hasDocs ? 'text-fg-70' : 'text-fg-40'}`} title={documentation === null ? 'Generate it in the Documentation tab first' : undefined}>
                  <input type="checkbox" checked={hasDocs && includeDocs} onChange={e => setIncludeDocs(e.target.checked)} disabled={busy || !hasDocs} /> Documentation{documentation === null && ' (none yet)'}
                </label>
              </Field>
            </div>

            {busy && (
              <div className="bg-surface-1 rounded-lg p-3">
                <div className="flex items-center gap-2 text-xs text-fg-70">
                  <Loader2 className="w-3.5 h-3.5 animate-spin text-violet-400" />
                  {phase === 'capturing' && (progress ? `Capturing ${progress.index + 1}/${progress.total} · ${progress.route}` : 'Starting capture…')}
                  {phase === 'building' && 'Building deck…'}
                  {phase === 'saving' && 'Saving to exports/…'}
                </div>
                {phase === 'capturing' && progress && (
                  <div className="mt-2 h-1 bg-surface-3 rounded overflow-hidden"><div className="h-full bg-violet-500 transition-all" style={{ width: `${((progress.index + 1) / progress.total) * 100}%` }} /></div>
                )}
              </div>
            )}

            {error && (
              <div className="flex items-start gap-2 text-xs text-red-300 bg-red-500/10 border border-red-500/20 rounded-lg p-3"><AlertTriangle className="w-3.5 h-3.5 mt-0.5 flex-shrink-0" />{error}</div>
            )}

            <div className="flex justify-end gap-2 pt-1">
              {busy && phase === 'capturing' && <button onClick={cancel} className="px-3 py-1.5 text-xs rounded-lg text-fg-60 hover:bg-surface-3">Cancel</button>}
              {!busy && <button onClick={onClose} className="px-3 py-1.5 text-xs rounded-lg text-fg-60 hover:bg-surface-3">Close</button>}
              <button onClick={run} disabled={busy || discovering || routes.length === 0} className="px-4 py-1.5 text-xs font-medium rounded-lg bg-violet-600 hover:bg-violet-500 disabled:opacity-40 text-white flex items-center gap-1.5">
                {format === 'pptx' ? <Presentation className="w-3.5 h-3.5" /> : <FileText className="w-3.5 h-3.5" />}
                Export
              </button>
            </div>
          </div>
        )}

        {phase === 'done' && result && (
          <div className="px-5 py-5 space-y-3 text-sm">
            <div className="flex items-center gap-2 text-emerald-300"><CheckCircle2 className="w-4 h-4" /> Saved <span className="font-mono text-xs">{result.filename}</span> <span className="text-fg-40 text-xs">({Math.round(result.bytes / 1024)} KB)</span></div>
            <div className="text-xs text-fg-40 break-all">{result.path}</div>
            <div className="flex justify-end gap-2 pt-1">
              <button onClick={() => { setPhase('idle'); setResult(null) }} className="px-3 py-1.5 text-xs rounded-lg text-fg-60 hover:bg-surface-3">Export another</button>
              <button onClick={() => bridge?.showInFolder?.(result.path)} className="px-4 py-1.5 text-xs font-medium rounded-lg bg-surface-3 hover:bg-surface-4 text-fg flex items-center gap-1.5"><FolderOpen className="w-3.5 h-3.5" /> Show in folder</button>
              <button onClick={onClose} className="px-4 py-1.5 text-xs font-medium rounded-lg bg-violet-600 hover:bg-violet-500 text-white">Done</button>
            </div>
          </div>
        )}
      </DialogContent>
    </Dialog>
  )
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <div className="text-[10px] uppercase tracking-wide text-fg-40 mb-1.5">{label}</div>
      {children}
    </div>
  )
}

function Seg({ value, onChange, options, disabled }: { value: string; onChange: (v: string) => void; options: { v: string; l: string }[]; disabled?: boolean }) {
  return (
    <div className={`inline-flex rounded-lg bg-surface-2 p-0.5 ${disabled ? 'opacity-50' : ''}`}>
      {options.map(o => (
        <button key={o.v} disabled={disabled} onClick={() => onChange(o.v)} aria-pressed={value === o.v}
          className={`px-2.5 py-1 text-xs rounded-md transition-colors ${value === o.v ? 'bg-violet-600 text-white' : 'text-fg-60 hover:text-white'}`}>{o.l}</button>
      ))}
    </div>
  )
}
