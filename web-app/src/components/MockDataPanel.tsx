// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Database, Loader2, Plus, Trash2, Download, Upload, RefreshCw, ChevronLeft, Sparkles, AlertTriangle } from 'lucide-react'
import { coerce, commitValueEdit, type ColType, type Json, type Primitive, type ValueEdit } from '../lib/mockDataEditing'
import { api, errorMessage } from '../lib/api'

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

type Shape = 'table' | 'records' | 'object' | 'invalid'
type DataFile = { path: string; size: number; shape: Shape; rows: number | null; editable: boolean; error?: string }
type Row = Record<string, Primitive>

interface MockDataPanelProps {
  apiUrl: string
  projectId: string
  /** Open this data/-relative file as soon as the list loads (inspector "Edit in Data"). */
  initialFile?: string | null
  /** A chat edit is in flight — saving would race with Kiro. */
  busy: boolean
  /** Pre-fill the chat with a migration prompt (empty state / "find more"). */
  onRequestMigration: (prompt: string) => void
  /** A save produced a new version. */
  onSaved: (version: { version: number }) => void
  onClose: () => void
}

const MIGRATION_PROMPT =
  "Extract all hard-coded sample/mock data from components into JSON files under `data/` " +
  "(a sibling of `src/`), import them with `import x from '../data/x.json'`, and keep arrays of " +
  "flat objects (one object per row, primitive values only). Use descriptive file names. " +
  "Do not change any visible behavior."

// ---------------------------------------------------------------------------
// CSV helpers (RFC 4180-ish; enough for spreadsheet round-trips)
// ---------------------------------------------------------------------------

function toCsv(rows: Row[], columns: string[]): string {
  const esc = (v: Primitive) => {
    if (v === null || v === undefined) return ''
    const s = String(v)
    return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s
  }
  return [columns.join(','), ...rows.map(r => columns.map(c => esc(r[c] ?? null)).join(','))].join('\n')
}

function parseCsv(text: string): { columns: string[]; rows: string[][] } {
  const rows: string[][] = []
  let row: string[] = []
  let cell = ''
  let quoted = false
  for (let i = 0; i < text.length; i++) {
    const ch = text[i]
    if (quoted) {
      if (ch === '"') {
        if (text[i + 1] === '"') { cell += '"'; i++ } else quoted = false
      } else cell += ch
    } else if (ch === '"') quoted = true
    else if (ch === ',') { row.push(cell); cell = '' }
    else if (ch === '\n' || ch === '\r') {
      if (ch === '\r' && text[i + 1] === '\n') i++
      row.push(cell); rows.push(row); row = []; cell = ''
    } else cell += ch
  }
  if (cell !== '' || row.length) { row.push(cell); rows.push(row) }
  const nonEmpty = rows.filter(r => r.some(c => c !== ''))
  const [columns = [], ...body] = nonEmpty
  return { columns: columns.map(c => c.trim()), rows: body }
}

/** Infer a column's type from the existing data; coerce CSV strings only when unambiguous. */
function columnTypes(rows: Row[], columns: string[]): Record<string, ColType> {
  const out: Record<string, ColType> = {}
  for (const c of columns) {
    const kinds = new Set(rows.map(r => r[c]).filter(v => v !== null && v !== undefined).map(v => typeof v))
    out[c] = kinds.size === 1 ? ([...kinds][0] as ColType) : kinds.size === 0 ? 'string' : 'mixed'
  }
  return out
}

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------

export function MockDataPanel(props: MockDataPanelProps) {
  return <ProjectMockDataPanel key={`${props.apiUrl}/${props.projectId}`} {...props} />
}

function ProjectMockDataPanel({ apiUrl, projectId, initialFile, busy, onRequestMigration, onSaved, onClose }: MockDataPanelProps) {
  const [files, setFiles] = useState<DataFile[] | null>(null)
  const [selected, setSelected] = useState<DataFile | null>(null)
  const [data, setData] = useState<Json | null>(null)
  const [shape, setShape] = useState<Shape>('object')
  const [dirty, setDirty] = useState(false)
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [csvPreview, setCsvPreview] = useState<{ columns: string[]; rows: Row[] } | null>(null)
  const csvInputRef = useRef<HTMLInputElement>(null)
  const lifetime = useRef<AbortController>(new AbortController())
  const fileRequest = useRef(0)
  const listRequest = useRef(0)
  const dataRef = useRef<Json>(null)
  const editRef = useRef<ValueEdit | null>(null)
  const [valueEdit, setValueEdit] = useState<ValueEdit | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    lifetime.current = controller
    return () => { controller.abort() }
  }, [])

  const replaceData = (next: Json) => { dataRef.current = next; setData(next) }
  const clearEdit = () => { editRef.current = null; setValueEdit(null) }
  const bufferEdit = (path: (string | number)[], value: string, type: ColType) => {
    const key = JSON.stringify(path)
    const edit = { key, path, value, type: editRef.current?.key === key ? editRef.current.type : type }
    editRef.current = edit
    setValueEdit(edit)
    setDirty(true)
  }
  const commitEdit = () => {
    const next = commitValueEdit(dataRef.current, editRef.current)
    if (editRef.current) { replaceData(next); clearEdit() }
    return next
  }

  const loadFiles = useCallback(async () => {
    const signal = lifetime.current.signal
    const request = ++listRequest.current
    try {
      const { data: d } = await api.mockData.list(apiUrl, projectId, signal)
      if (!signal.aborted && request === listRequest.current) setFiles(d.files || [])
    } catch {
      if (!signal.aborted && request === listRequest.current) setFiles([])
    }
  }, [apiUrl, projectId])

  useEffect(() => { loadFiles() }, [loadFiles])

  // Auto-open the requested file once (deep link from the inspector).
  const openedInitial = useRef(false)
  useEffect(() => {
    if (openedInitial.current || !initialFile || !files) return
    const f = files.find(x => x.path === initialFile && x.editable)
    if (f) { openedInitial.current = true; openFile(f) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [files, initialFile])

  const openFile = async (f: DataFile) => {
    const signal = lifetime.current.signal
    const request = ++fileRequest.current
    setLoading(true); setError(null)
    try {
      const r = await api.mockData.get<Json>(apiUrl, projectId, f.path, signal)
      const d = r.data
      if (signal.aborted || request !== fileRequest.current) return
      if (!r.ok) { setError(errorMessage(d, 'Could not open file')); return }
      setSelected(f); replaceData(d.data); clearEdit(); setShape(d.shape); setDirty(false); setCsvPreview(null)
    } catch (e) {
      if (!signal.aborted && request === fileRequest.current) setError(String(e))
    } finally {
      if (!signal.aborted && request === fileRequest.current) setLoading(false)
    }
  }

  const save = async () => {
    if (!selected || busy || saving) return
    const next = commitEdit()
    const signal = lifetime.current.signal
    const request = fileRequest.current
    setSaving(true); setError(null)
    try {
      const r = await api.mockData.save(apiUrl, projectId, selected.path, next, signal)
      const d = r.data
      if (signal.aborted || request !== fileRequest.current) return
      if (!r.ok) { setError(errorMessage(d, 'Save failed')); return }
      setDirty(false)
      onSaved(d.version)
      loadFiles()
    } catch (e) {
      if (!signal.aborted && request === fileRequest.current) setError(String(e))
    } finally {
      if (!signal.aborted && request === fileRequest.current) setSaving(false)
    }
  }

  // ---- table editing --------------------------------------------------------

  const rows = useMemo(() => (shape === 'table' && Array.isArray(data) ? (data as Row[]) : []), [shape, data])
  const columns = useMemo(() => {
    const cols: string[] = []
    for (const r of rows) for (const k of Object.keys(r)) if (!cols.includes(k)) cols.push(k)
    return cols
  }, [rows])
  const types = useMemo(() => columnTypes(rows, columns), [rows, columns])

  // Cell edits are buffered as raw text while the cell has focus and only
  // coerced on commit (blur/Enter). Coercing every keystroke made numbers
  // impossible to type: "-" became the string "-" (flipping the column to
  // mixed for good) and "1." collapsed to 1 so "1.5" typed as 15.
  const addRow = () => {
    const blank: Row = {}
    for (const c of columns) blank[c] = types[c] === 'number' ? 0 : types[c] === 'boolean' ? false : ''
    // Auto-increment an `id` column when it's numeric
    if ('id' in blank && types.id === 'number') blank.id = Math.max(0, ...rows.map(r => Number(r.id) || 0)) + 1
    replaceData([...rows, blank]); setDirty(true)
  }
  const deleteRow = (ri: number) => { replaceData(rows.filter((_, i) => i !== ri)); clearEdit(); setDirty(true) }

  const exportCsv = () => {
    if (!selected) return
    const blob = new Blob([toCsv(rows, columns)], { type: 'text/csv' })
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob)
    a.download = selected.path.replace(/\.json$/, '.csv').replace(/\//g, '_')
    a.click()
    URL.revokeObjectURL(a.href)
  }

  const onCsvChosen = async (file: File) => {
    const signal = lifetime.current.signal
    const request = fileRequest.current
    const text = await file.text()
    if (signal.aborted || request !== fileRequest.current) return
    const parsed = parseCsv(text)
    if (parsed.columns.length === 0) { setError('CSV has no header row'); return }
    const t = columnTypes(rows, parsed.columns)
    const newRows: Row[] = parsed.rows.map(r => {
      const obj: Row = {}
      parsed.columns.forEach((c, i) => { obj[c] = coerce(r[i] ?? '', t[c] === 'mixed' ? 'string' : t[c]) })
      return obj
    })
    setCsvPreview({ columns: parsed.columns, rows: newRows })
  }

  // ---- tree editing (object / records) --------------------------------------

  const renderTree = (node: Json, path: (string | number)[], depth = 0): React.ReactNode => {
    if (node === null || typeof node !== 'object') {
      const t: ColType = typeof node === 'number' ? 'number' : typeof node === 'boolean' ? 'boolean' : 'string'
      return (
        <input
          className="bg-surface-2 border border-line-2 rounded px-1.5 py-0.5 text-xs text-fg-80 w-full min-w-[80px] focus:outline-none focus:border-violet-500/50"
          value={valueEdit?.key === JSON.stringify(path) ? valueEdit.value : node === null ? '' : String(node)}
          placeholder={node === null ? 'null' : ''}
          disabled={saving}
          onChange={e => bufferEdit(path, e.target.value, t)}
          onBlur={commitEdit}
          onKeyDown={e => { if (e.key === 'Enter') e.currentTarget.blur() }}
        />
      )
    }
    const entries = Array.isArray(node) ? node.map((v, i) => [i, v] as const) : Object.entries(node)
    return (
      <div className={depth > 0 ? 'pl-3 border-l border-line-1' : ''}>
        {entries.map(([k, v]) => (
          <div key={String(k)} className="flex items-start gap-2 py-0.5">
            <span className="text-[11px] font-mono text-fg-40 pt-1 min-w-[70px] truncate" title={String(k)}>{String(k)}</span>
            <div className="flex-1 min-w-0">{renderTree(v as Json, [...path, k], depth + 1)}</div>
          </div>
        ))}
      </div>
    )
  }

  // ---- render ----------------------------------------------------------------

  const header = (
    <div className="flex items-center justify-between mb-2">
      <div className="flex items-center gap-2 text-xs text-fg-40 font-medium">
        {selected ? (
          <button disabled={saving} onClick={() => { if (!dirty || confirm('Discard unsaved changes?')) { fileRequest.current++; setSelected(null); replaceData(null); clearEdit(); setDirty(false); setError(null); setCsvPreview(null) } }} className="hover:text-fg-70 flex items-center gap-1">
            <ChevronLeft className="w-3.5 h-3.5" /> Data
          </button>
        ) : (
          <><Database className="w-3.5 h-3.5" /> Data ({files?.length ?? '…'})</>
        )}
        {selected && <span className="text-fg-70 font-mono">data/{selected.path}</span>}
      </div>
      <div className="flex items-center gap-1">
        {!selected && <button onClick={loadFiles} className="p-1 text-fg-40 hover:text-fg-70" title="Refresh"><RefreshCw className="w-3 h-3" /></button>}
        <button onClick={onClose} className="text-fg-40 hover:text-fg-70 text-xs px-1">✕</button>
      </div>
    </div>
  )

  const migrateButton = (label: string) => (
    <button
      onClick={() => onRequestMigration(MIGRATION_PROMPT)}
      className="flex items-center gap-1.5 px-2.5 py-1.5 text-[11px] font-medium bg-violet-500/20 text-violet-300 rounded-lg hover:bg-violet-500/30 transition-colors"
    >
      <Sparkles className="w-3 h-3" /> {label}
    </button>
  )

  if (!selected) {
    return (
      <div className="w-[360px]">
        {header}
        {files === null ? (
          <div className="text-xs text-fg-30 py-2 flex items-center gap-2"><Loader2 className="w-3 h-3 animate-spin" /> Loading…</div>
        ) : files.length === 0 ? (
          <div className="space-y-2 py-1">
            <p className="text-xs text-fg-50">No editable data yet. Sample data becomes editable here once it lives in <code className="text-fg-70">data/*.json</code>.</p>
            {migrateButton('Move sample data to data/')}
          </div>
        ) : (
          <div className="space-y-1">
            {files.map(f => (
              <button
                key={f.path}
                onClick={() => f.editable && openFile(f)}
                disabled={!f.editable}
                className="w-full text-left px-2.5 py-1.5 rounded-lg hover:bg-surface-3 transition-colors disabled:opacity-40 disabled:cursor-not-allowed flex items-center justify-between gap-2"
                title={f.error || (f.editable ? 'Edit' : 'Too large to edit here')}
              >
                <div className="min-w-0">
                  <div className="text-xs text-fg-80 font-mono truncate">{f.path}</div>
                  <div className="text-[10px] text-fg-30">
                    {f.shape === 'invalid' ? 'invalid JSON' : f.shape}{f.rows !== null ? ` · ${f.rows} rows` : ''} · {f.size < 1024 ? `${f.size} B` : `${(f.size / 1024).toFixed(0)} KB`}
                  </div>
                </div>
                {f.shape === 'invalid' && <AlertTriangle className="w-3.5 h-3.5 text-amber-400 flex-shrink-0" />}
              </button>
            ))}
            <div className="pt-2 border-t border-line-1 mt-2">{migrateButton('Find more data in components')}</div>
          </div>
        )}
        {error && <div className="mt-2 text-[11px] text-red-400">{error}</div>}
      </div>
    )
  }

  return (
    <div className="relative w-[560px] max-w-[80vw]">
      {header}
      {loading ? (
        <div className="text-xs text-fg-30 py-4 flex items-center gap-2"><Loader2 className="w-3 h-3 animate-spin" /> Loading…</div>
      ) : shape === 'table' ? (
        <div className="max-h-[340px] overflow-auto rounded-lg border border-line-1">
          <table className="w-full text-xs">
            <thead className="sticky top-0 bg-elevated">
              <tr>
                {columns.map(c => <th key={c} className="text-left px-2 py-1.5 text-fg-40 font-medium border-b border-line-1 whitespace-nowrap">{c} <span className="text-fg-20 font-normal">{types[c] !== 'mixed' && types[c] !== 'string' ? types[c] : ''}</span></th>)}
                <th className="w-8 border-b border-line-1" />
              </tr>
            </thead>
            <tbody>
              {rows.map((r, ri) => (
                <tr key={ri} className="group hover:bg-surface-1">
                  {columns.map(c => (
                    <td key={c} className="px-1 py-0.5 border-b border-line-1">
                      <input
                        className="bg-transparent px-1 py-0.5 text-fg-80 w-full min-w-[60px] focus:outline-none focus:bg-surface-2 rounded"
                        value={valueEdit?.key === JSON.stringify([ri, c]) ? valueEdit.value : (r[c] === null || r[c] === undefined ? '' : String(r[c]))}
                        placeholder={r[c] === null ? 'null' : ''}
                        disabled={saving}
                        onChange={e => bufferEdit([ri, c], e.target.value, types[c])}
                        onBlur={commitEdit}
                        onKeyDown={e => { if (e.key === 'Enter') (e.target as HTMLInputElement).blur() }}
                      />
                    </td>
                  ))}
                  <td className="border-b border-line-1 text-center">
                    <button disabled={saving} onClick={() => deleteRow(ri)} className="p-0.5 text-fg-20 hover:text-red-400 opacity-0 group-hover:opacity-100" title="Delete row"><Trash2 className="w-3 h-3" /></button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div className="max-h-[340px] overflow-auto text-xs">
          {shape === 'records' && <div className="text-[10px] text-fg-30 mb-1">Nested data — primitive values are editable; structure is read-only.</div>}
          {renderTree(data as Json, [])}
        </div>
      )}

      {error && <div className="mt-2 text-[11px] text-red-400">{error}</div>}

      <div className="flex items-center justify-between mt-3 pt-2 border-t border-line-1">
        <div className="flex items-center gap-1">
          {shape === 'table' && (
            <>
              <button disabled={saving} onClick={addRow} className="flex items-center gap-1 px-2 py-1 text-[11px] text-fg-60 hover:text-fg hover:bg-surface-3 rounded"><Plus className="w-3 h-3" /> Row</button>
              <button onClick={exportCsv} className="flex items-center gap-1 px-2 py-1 text-[11px] text-fg-60 hover:text-fg hover:bg-surface-3 rounded" title="Download as CSV"><Download className="w-3 h-3" /> CSV</button>
              <button disabled={saving} onClick={() => csvInputRef.current?.click()} className="flex items-center gap-1 px-2 py-1 text-[11px] text-fg-60 hover:text-fg hover:bg-surface-3 rounded" title="Replace rows from a CSV file"><Upload className="w-3 h-3" /> Import CSV</button>
              <input ref={csvInputRef} type="file" accept=".csv,text/csv" className="hidden" onChange={e => { const f = e.target.files?.[0]; if (f) onCsvChosen(f); e.target.value = '' }} />
            </>
          )}
        </div>
        <div className="flex items-center gap-2">
          {dirty && <span className="text-[10px] text-amber-400">unsaved</span>}
          <button
            onClick={save}
            disabled={!dirty || busy || saving}
            className="px-3 py-1.5 text-xs font-medium bg-violet-600 hover:bg-violet-700 text-white rounded-lg disabled:opacity-30 transition-colors"
            title={busy ? 'Wait for the current edit to finish' : 'Save and create a new version'}
          >
            {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : 'Save'}
          </button>
        </div>
      </div>

      {csvPreview && (
        <div className="absolute inset-0 bg-elevated rounded-xl p-3 flex flex-col">
          <div className="text-xs text-fg-70 font-medium mb-1">Replace {rows.length} rows with {csvPreview.rows.length} from CSV?</div>
          <div className="text-[10px] text-fg-30 mb-2">Columns: {csvPreview.columns.join(', ')}</div>
          <div className="flex-1 overflow-auto rounded border border-line-1">
            <table className="w-full text-[11px]">
              <thead className="sticky top-0 bg-elevated"><tr>{csvPreview.columns.map(c => <th key={c} className="text-left px-2 py-1 text-fg-40 border-b border-line-1">{c}</th>)}</tr></thead>
              <tbody>{csvPreview.rows.slice(0, 20).map((r, i) => <tr key={i}>{csvPreview.columns.map(c => <td key={c} className="px-2 py-0.5 text-fg-70 border-b border-line-1 truncate max-w-[140px]">{String(r[c] ?? '')}</td>)}</tr>)}</tbody>
            </table>
            {csvPreview.rows.length > 20 && <div className="text-[10px] text-fg-30 px-2 py-1">…and {csvPreview.rows.length - 20} more</div>}
          </div>
          <div className="flex justify-end gap-2 mt-2">
            <button onClick={() => setCsvPreview(null)} className="px-3 py-1.5 text-xs text-fg-60 hover:text-fg">Cancel</button>
            <button onClick={() => { replaceData(csvPreview.rows); clearEdit(); setDirty(true); setCsvPreview(null) }} className="px-3 py-1.5 text-xs font-medium bg-violet-600 hover:bg-violet-700 text-white rounded-lg">Replace</button>
          </div>
        </div>
      )}
    </div>
  )
}
