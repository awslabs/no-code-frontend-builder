// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react'
import { X, ChevronRight, ChevronDown, FileCode2, Folder, FolderOpen, Copy, Check, Loader2, Lock, ExternalLink } from 'lucide-react'
import { createHighlighterCore, type HighlighterCore, type ThemedToken } from 'shiki/core'
import { useBuilderTheme } from '@/hooks/useBuilderTheme'
import { createJavaScriptRegexEngine } from 'shiki/engine/javascript'
import { api, errorMessage } from '../lib/api'
import { useFitToBounds } from '@/hooks/useFitToBounds'

export type FileNode = {
  name: string
  path: string
  type: 'dir' | 'file'
  size?: number
  language?: string
  children?: FileNode[]
}

export type CodeTarget = { file: string; line?: number }

type Props = {
  apiUrl: string
  projectId: string
  /** Open this file (and scroll to the line) when set; changes re-trigger. */
  target: CodeTarget | null
  onOpenInKiro?: () => void
  kiroIdeAvailable?: boolean
  onClose: () => void
}

const LANG_ALIASES: Record<string, string> = { js: 'javascript', ts: 'typescript', md: 'markdown', text: 'text', binary: 'text', yaml: 'yaml', xml: 'xml', scss: 'scss' }
// One Shiki theme per builder scheme; both are loaded so switching the builder
// theme only re-tokenises, it does not refetch.
const SHIKI_THEMES = { dark: 'github-dark-default', light: 'github-light-default' } as const

function tokenStyle(t: ThemedToken): CSSProperties {
  const fs = t.fontStyle ?? 0
  return {
    color: t.color,
    fontStyle: fs & 1 ? 'italic' : undefined,
    fontWeight: fs & 2 ? 'bold' : undefined,
    textDecoration: fs & 4 ? 'underline' : undefined,
  }
}

let highlighterPromise: Promise<HighlighterCore> | null = null
function getHighlighter(): Promise<HighlighterCore> {
  if (!highlighterPromise) {
    highlighterPromise = createHighlighterCore({
      themes: [import('@shikijs/themes/github-dark-default'), import('@shikijs/themes/github-light-default')],
      langs: [
        import('@shikijs/langs/tsx'), import('@shikijs/langs/typescript'), import('@shikijs/langs/jsx'),
        import('@shikijs/langs/javascript'), import('@shikijs/langs/json'), import('@shikijs/langs/css'),
        import('@shikijs/langs/scss'), import('@shikijs/langs/html'), import('@shikijs/langs/markdown'),
        import('@shikijs/langs/yaml'), import('@shikijs/langs/xml'),
      ],
      engine: createJavaScriptRegexEngine(),
    })
  }
  return highlighterPromise
}

async function tokenise(content: string, language: string, theme: 'dark' | 'light'): Promise<ThemedToken[][]> {
  const hl = await getHighlighter()
  const lang = LANG_ALIASES[language] ?? language
  const loaded = hl.getLoadedLanguages()
  // Tokens are rendered as React elements below — no HTML string is ever injected.
  return hl.codeToTokensBase(content, { lang: loaded.includes(lang) ? lang : 'text', theme: SHIKI_THEMES[theme] })
}


function formatSize(n?: number) {
  if (n == null) return ''
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(1)} MB`
}

function TreeNode({ node, depth, selected, expanded, onToggle, onOpen }: {
  node: FileNode; depth: number; selected: string | null; expanded: Set<string>
  onToggle: (path: string) => void; onOpen: (node: FileNode) => void
}) {
  const isDir = node.type === 'dir'
  const open = expanded.has(node.path)
  return (
    <div>
      <button
        onClick={() => (isDir ? onToggle(node.path) : onOpen(node))}
        className={`w-full text-left flex items-center gap-1.5 py-[3px] pr-2 text-[12px] hover:bg-surface-2 ${selected === node.path ? 'bg-violet-500/20 text-fg' : 'text-fg-70'}`}
        style={{ paddingLeft: 8 + depth * 14 }}
        title={node.path}
      >
        {isDir ? (open ? <ChevronDown className="w-3 h-3 text-fg-40 flex-shrink-0" /> : <ChevronRight className="w-3 h-3 text-fg-40 flex-shrink-0" />) : <span className="w-3 flex-shrink-0" />}
        {isDir ? (open ? <FolderOpen className="w-3.5 h-3.5 text-amber-300/80 flex-shrink-0" /> : <Folder className="w-3.5 h-3.5 text-amber-300/80 flex-shrink-0" />) : <FileCode2 className="w-3.5 h-3.5 text-sky-300/70 flex-shrink-0" />}
        <span className="truncate">{node.name}</span>
      </button>
      {isDir && open && node.children?.map(c => (
        <TreeNode key={c.path} node={c} depth={depth + 1} selected={selected} expanded={expanded} onToggle={onToggle} onOpen={onOpen} />
      ))}
    </div>
  )
}

export function CodeViewPanel({ apiUrl, projectId, target, onOpenInKiro, kiroIdeAvailable, onClose }: Props) {
  const [tree, setTree] = useState<FileNode[] | null>(null)
  const [expanded, setExpanded] = useState<Set<string>>(new Set(['src']))
  const [selected, setSelected] = useState<string | null>(null)
  const [file, setFile] = useState<{ path: string; language: string; content: string | null; reason?: string; size: number } | null>(null)
  const [tokens, setTokens] = useState<ThemedToken[][] | null>(null)
  const [line, setLine] = useState<number | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)
  const contentRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    let alive = true
    api.files.tree(apiUrl, projectId).then(r => { if (alive) setTree(r.data.tree || []) }).catch(() => { if (alive) setTree([]) })
    return () => { alive = false }
  }, [apiUrl, projectId])

  // Re-tokenise the open file when the builder theme flips. A ref keeps
  // openFile's identity stable (it is a dependency of the deep-link effect).
  const builderTheme = useBuilderTheme()
  const builderThemeRef = useRef(builderTheme)
  useEffect(() => {
    builderThemeRef.current = builderTheme
    if (file?.content != null) tokenise(file.content, file.language, builderTheme).then(setTokens).catch(() => {})
  }, [builderTheme]) // eslint-disable-line react-hooks/exhaustive-deps

  const openFile = useCallback(async (path: string, atLine?: number) => {
    setLoading(true); setError(null); setSelected(path); setLine(atLine ?? null)
    // expand ancestors so the tree shows where we are
    const parts = path.split('/')
    setExpanded(prev => { const n = new Set(prev); for (let i = 1; i < parts.length; i++) n.add(parts.slice(0, i).join('/')); return n })
    try {
      const r = await api.files.get(apiUrl, projectId, path)
      const d = r.data
      if (!r.ok) { setError(errorMessage(d, `Could not open ${path}`)); setFile(null); setTokens(null); return }
      setFile(d)
      if (d.content == null) { setTokens(null); return }
      setTokens(await tokenise(d.content, d.language, builderThemeRef.current))
    } catch (e) {
      setError(String(e)); setFile(null); setTokens(null)
    } finally {
      setLoading(false)
    }
  }, [apiUrl, projectId])

  // Deep link (inspector / errors / a11y): open and scroll to the line.
  useEffect(() => {
    if (target?.file) openFile(target.file, target.line)
  }, [target, openFile])

  useEffect(() => {
    if (!line || !contentRef.current) return
    const el = contentRef.current.querySelector<HTMLElement>(`[data-line="${line}"]`)
    el?.scrollIntoView({ block: 'center' })
  }, [tokens, line])

  // One <span class="line"> per source line, numbered, with the target line marked.
  const numbered = useMemo(() => {
    if (!tokens) return null
    return (
      <pre className="shiki">
        {tokens.map((lineTokens, i) => {
          const n = i + 1
          return (
            <span key={n} className={`line${line === n ? ' ncfb-line-hit' : ''}`} data-line={n}>
              <span className="ncfb-ln">{n}</span>
              {lineTokens.map((t, j) => (
                <span key={j} style={tokenStyle(t)}>{t.content}</span>
              ))}
            </span>
          )
        })}
      </pre>
    )
  }, [tokens, line])

  const fit = useFitToBounds<HTMLDivElement>(1080)

  const copyPath = () => {
    if (!file) return
    navigator.clipboard.writeText(file.path).then(() => { setCopied(true); setTimeout(() => setCopied(false), 1200) }).catch(() => {})
  }

  return (
    <div ref={fit.ref} style={fit.style} role="region" aria-label="Code viewer" className="absolute top-full left-0 mt-2 z-50 bg-elevated border border-line-2 rounded-xl shadow-2xl h-[560px] flex flex-col overflow-hidden">
      <div className="flex items-center justify-between px-3 py-2 border-b border-line-2">
        <div className="flex items-center gap-2 text-xs text-fg-60">
          <FileCode2 className="w-3.5 h-3.5 text-violet-400" />
          <span className="font-medium text-fg-80">Code</span>
          <span className="text-fg-40 flex items-center gap-1"><Lock className="w-3 h-3" /> read-only</span>
        </div>
        <div className="flex items-center gap-1">
          {onOpenInKiro && (
            <span className="inline-flex" title={kiroIdeAvailable === false ? 'Please install Kiro IDE from https://kiro.dev/ and restart No-Code Frontend Builder' : 'Edit this project in Kiro IDE'}>
              <button onClick={onOpenInKiro} disabled={kiroIdeAvailable === false} className="flex items-center gap-1.5 px-2 py-1 rounded-lg text-[11px] text-fg-70 hover:bg-surface-3 disabled:opacity-40 disabled:cursor-not-allowed">
                <ExternalLink className="w-3.5 h-3.5" /> Open in Kiro IDE
              </button>
            </span>
          )}
          <button onClick={onClose} aria-label="Close code viewer" title="Close" className="p-1.5 rounded-lg hover:bg-surface-3 text-fg-50 hover:text-fg-80"><X className="w-3.5 h-3.5" aria-hidden="true" /></button>
        </div>
      </div>

      <div className="flex flex-1 min-h-0">
        {/* Explorer */}
        <div className="w-56 border-r border-line-2 flex flex-col bg-background">
          <div className="px-3 py-1.5 text-[10px] uppercase tracking-wide text-fg-40 border-b border-line-1">Explorer</div>
          <div className="flex-1 overflow-auto py-1">
            {tree === null ? <div className="px-3 py-2 text-xs text-fg-30 flex items-center gap-2"><Loader2 className="w-3 h-3 animate-spin" /> Loading…</div>
              : tree.length === 0 ? <div className="px-3 py-2 text-xs text-fg-30">No files</div>
              : tree.map(n => (
                <TreeNode key={n.path} node={n} depth={0} selected={selected} expanded={expanded}
                  onToggle={p => setExpanded(prev => { const s = new Set(prev); if (s.has(p)) s.delete(p); else s.add(p); return s })}
                  onOpen={n => openFile(n.path)} />
              ))}
          </div>
        </div>

        {/* Content */}
        <div className="flex-1 flex flex-col min-w-0 bg-elevated">
          <div className="h-8 flex items-center justify-between px-3 border-b border-line-2 bg-elevated">
            {file ? (
              <>
                <div className="flex items-center gap-2 min-w-0 text-[11px] text-fg-80 font-mono">
                  <span className="truncate">{file.path}</span>
                  {line && <span className="text-violet-300">:{line}</span>}
                  <span className="text-fg-40">{formatSize(file.size)}</span>
                </div>
                <button onClick={copyPath} className="p-1 rounded hover:bg-surface-3 text-fg-40 hover:text-fg-80" title="Copy path">
                  {copied ? <Check className="w-3.5 h-3.5 text-emerald-300" /> : <Copy className="w-3.5 h-3.5" />}
                </button>
              </>
            ) : <span className="text-[11px] text-fg-30">Select a file</span>}
          </div>
          <div ref={contentRef} className="flex-1 overflow-auto ncfb-code">
            {loading && <div className="p-4 text-xs text-fg-40 flex items-center gap-2"><Loader2 className="w-3 h-3 animate-spin" /> Opening…</div>}
            {!loading && error && <div className="p-4 text-xs text-red-300">{error}</div>}
            {!loading && !error && file && file.content == null && (
              <div className="p-6 text-xs text-fg-40">{file.reason || 'Cannot display this file'}</div>
            )}
            {!loading && !error && file && file.content != null && (
              numbered
                ? numbered
                : <pre className="p-4 text-[12px] leading-5 text-fg-80 font-mono whitespace-pre">{file.content}</pre>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}
