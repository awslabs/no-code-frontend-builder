// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useCallback, useEffect, useMemo, useState } from 'react'
import { ReactFlow, Background, Controls, MarkerType, type Node, type Edge, type NodeProps, Handle, Position } from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import { X, Camera, Download, List, GitBranch, Loader2, AlertTriangle } from 'lucide-react'
import { layoutFlow, renderFlowMapPng, NODE_W, NODE_H, THUMB_H, type NavigationMap } from '@/lib/flowLayout'
import { useBuilderTheme } from '@/hooks/useBuilderTheme'
import { useFitToBounds } from '@/hooks/useFitToBounds'

type Props = {
  apiUrl: string
  projectId: string
  map: NavigationMap | null
  loading: boolean
  /** Navigate the preview to a route. */
  onNavigate: (path: string) => void
  /** Run "capture all pages" (desktop only); resolves when screenshots are saved. */
  onCaptureAll?: () => Promise<void>
  capturing: boolean
  onRefresh: () => void
  onClose: () => void
}

type ScreenData = { label: string; path: string; thumb: string | null; onNavigate: (p: string) => void }

function ScreenNode({ data }: NodeProps<Node<ScreenData>>) {
  return (
    <div
      onDoubleClick={() => data.onNavigate(data.path)}
      title={`${data.path} — double-click to open in the preview`}
      className="rounded-xl border border-line-2 bg-elevated shadow-lg overflow-hidden cursor-pointer hover:border-violet-500/50 transition-colors"
      style={{ width: NODE_W, height: NODE_H }}
    >
      <Handle type="target" position={Position.Left} className="!bg-violet-400 !w-2 !h-2 !border-0" />
      <div className="m-2 rounded-md overflow-hidden bg-surface-3" style={{ height: THUMB_H }}>
        {data.thumb
          ? <img src={data.thumb} alt="" className="w-full h-full object-cover object-top" draggable={false} />
          : <div className="w-full h-full flex items-center justify-center text-[10px] text-fg-30">No capture yet</div>}
      </div>
      <div className="px-3">
        <div className="text-xs font-semibold text-fg-90 truncate">{data.label}</div>
        <div className="text-[10px] font-mono text-fg-40 truncate">{data.path}</div>
      </div>
      <Handle type="source" position={Position.Right} className="!bg-violet-400 !w-2 !h-2 !border-0" />
    </div>
  )
}

const nodeTypes = { screen: ScreenNode }

export function FlowMapPanel({ apiUrl, projectId, map, loading, onNavigate, onCaptureAll, capturing, onRefresh, onClose }: Props) {
  const [view, setView] = useState<'map' | 'list'>('map')
  const [exporting, setExporting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // The map is builder chrome, so it follows the builder theme; the
  // thumbnails inside it are screenshots and show whatever the preview showed.
  const builderTheme = useBuilderTheme()
  const dark = builderTheme === 'dark'

  const layout = useMemo(() => map ? layoutFlow(map.routes, map.edges) : null, [map])

  const nodes: Node<ScreenData>[] = useMemo(() => (layout?.nodes ?? []).map(n => ({
    id: n.path, type: 'screen', position: { x: n.x, y: n.y }, draggable: true,
    data: {
      label: n.label, path: n.path,
      thumb: map?.thumbnails[n.path] ? `${apiUrl}/projects/${projectId}/screenshots/${map.thumbnails[n.path]}` : null,
      onNavigate,
    },
  })), [layout, map, apiUrl, projectId, onNavigate])

  const edges: Edge[] = useMemo(() => (layout?.edges ?? []).map(e => ({
    id: `${e.from}→${e.to}`, source: e.from, target: e.to, label: e.label || undefined, type: 'smoothstep', animated: false,
    style: { stroke: '#8b5cf6', strokeWidth: 1.5 },
    labelStyle: { fill: dark ? '#a1a1aa' : '#52525b', fontSize: 10 }, labelBgStyle: { fill: dark ? '#18181b' : '#ffffff' },
    markerEnd: { type: MarkerType.ArrowClosed, color: '#8b5cf6', width: 16, height: 16 },
  })), [layout, dark])

  useEffect(() => { setError(null) }, [map])

  const exportPng = useCallback(async () => {
    if (!map) return
    setExporting(true); setError(null)
    try {
      const png = await renderFlowMapPng(apiUrl, projectId, map, 'Screen flow', builderTheme)
      if (!png) throw new Error(window.noCodeFrontendBuilder?.renderImage ? 'Nothing to export' : 'PNG export is available in the desktop app')
      const a = document.createElement('a')
      a.href = `data:image/png;base64,${png}`
      a.download = 'screen-flow.png'
      a.click()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setExporting(false)
    }
  }, [apiUrl, projectId, map, builderTheme])

  const fit = useFitToBounds<HTMLDivElement>(920)
  const routes = map?.routes ?? []
  const hasThumbs = !!map && Object.keys(map.thumbnails).length > 0

  return (
    <div ref={fit.ref} style={fit.style} role="region" aria-label="Page map" className="absolute top-full left-0 mt-2 z-50 bg-elevated border border-line-2 rounded-xl shadow-2xl overflow-hidden">
      <div className="flex items-center justify-between px-3 py-2 border-b border-line-2">
        <div className="flex items-center gap-2 text-xs text-fg-60">
          <GitBranch className="w-3.5 h-3.5 text-violet-400" />
          <span className="font-medium text-fg-80">Screen flow</span>
          <span className="text-fg-40">{routes.length} page{routes.length === 1 ? '' : 's'} · {map?.edges.length ?? 0} link{(map?.edges.length ?? 0) === 1 ? '' : 's'}</span>
          {!!map?.unresolved && (
            <span className="flex items-center gap-1 text-amber-300/70" title="Links whose target is computed at runtime, external, or not a route in this app">
              <AlertTriangle className="w-3 h-3" /> {map.unresolved} link{map.unresolved === 1 ? '' : 's'} couldn't be resolved
            </span>
          )}
        </div>
        <div className="flex items-center gap-1">
          <button onClick={() => setView(v => v === 'map' ? 'list' : 'map')} className="p-1.5 rounded-lg hover:bg-surface-3 text-fg-50 hover:text-fg-80" title={view === 'map' ? 'Compact list' : 'Flow map'}>
            {view === 'map' ? <List className="w-3.5 h-3.5" /> : <GitBranch className="w-3.5 h-3.5" />}
          </button>
          {onCaptureAll && (
            <button onClick={() => onCaptureAll().then(onRefresh)} disabled={capturing || routes.length === 0} className="flex items-center gap-1.5 px-2 py-1 rounded-lg text-[11px] text-fg-70 hover:bg-surface-3 disabled:opacity-40" title="Capture every page for thumbnails">
              {capturing ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Camera className="w-3.5 h-3.5" />} {hasThumbs ? 'Recapture' : 'Capture all pages'}
            </button>
          )}
          <button onClick={exportPng} disabled={exporting || routes.length === 0} className="flex items-center gap-1.5 px-2 py-1 rounded-lg text-[11px] text-fg-70 hover:bg-surface-3 disabled:opacity-40" title="Export the flow map as PNG">
            {exporting ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Download className="w-3.5 h-3.5" />} PNG
          </button>
          <button onClick={onClose} className="p-1.5 rounded-lg hover:bg-surface-3 text-fg-50 hover:text-fg-80"><X className="w-3.5 h-3.5" /></button>
        </div>
      </div>

      {error && <div className="px-3 py-1.5 text-[11px] text-red-300 bg-red-500/10 border-b border-red-500/20">{error}</div>}

      {loading && !map ? (
        <div className="h-[420px] flex items-center justify-center text-fg-40 text-xs"><Loader2 className="w-4 h-4 animate-spin mr-2" /> Reading routes…</div>
      ) : routes.length === 0 ? (
        <div className="h-[200px] flex items-center justify-center text-fg-30 text-xs">No routes found</div>
      ) : view === 'list' ? (
        <div className="p-2 max-h-[420px] overflow-auto space-y-1">
          {routes.map(r => (
            <button key={r.path} onClick={() => onNavigate(r.path)} className="w-full text-left px-2.5 py-1.5 rounded-lg hover:bg-surface-3 transition-colors">
              <div className="text-xs text-fg-80 font-medium">{r.label}</div>
              <div className="text-[10px] text-fg-30 font-mono">{r.path}</div>
            </button>
          ))}
        </div>
      ) : (
        <div className="h-[460px] ncfb-flow">
          <ReactFlow
            nodes={nodes}
            edges={edges}
            nodeTypes={nodeTypes}
            fitView
            fitViewOptions={{ padding: 0.15, maxZoom: 1 }}
            minZoom={0.2}
            maxZoom={1.5}
            nodesConnectable={false}
            elementsSelectable={false}
            proOptions={{ hideAttribution: true }}
            colorMode={builderTheme}
          >
            <Background gap={24} color={dark ? '#2a2a30' : '#d4d4d8'} />
            <Controls showInteractive={false} position="bottom-right" />
          </ReactFlow>
        </div>
      )}
    </div>
  )
}
