// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { lazy, Suspense } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'

// The only module that imports react-markdown and remark-gfm. App.tsx loads
// it through React.lazy so the remark/micromark/mdast dependency tree stays
// out of the entry chunk; nothing on the home screen renders markdown.
const MermaidDiagram = lazy(() => import('@/components/MermaidDiagram').then(m => ({ default: m.MermaidDiagram })))

/** GitHub-flavoured markdown with the default element renderers (chat). */
export function Markdown({ children }: { children: string }) {
  return <ReactMarkdown remarkPlugins={[remarkGfm]}>{children}</ReactMarkdown>
}

/** The architecture document: GFM plus the styled renderers and Mermaid blocks. */
export function ArchitectureMarkdown({ children }: { children: string }) {
  return (
    <ReactMarkdown
      remarkPlugins={[remarkGfm]}
      components={{
        h1: ({children}) => (
          <h1 className="text-3xl md:text-4xl font-bold text-fg mb-2 flex items-center gap-3">
            {children}
          </h1>
        ),
        h2: ({children}) => (
          <h2 className="text-xl md:text-2xl font-semibold text-fg mt-10 mb-4 flex items-center gap-2 border-b border-line-2 pb-3">
            {children}
          </h2>
        ),
        h3: ({children}) => (
          <h3 className="text-lg font-medium text-fg-90 mt-6 mb-3">{children}</h3>
        ),
        p: ({children, node}) => {
          // Get raw text content to check for ASCII art
          const text = node?.children?.map((c: {type: string, value?: string}) => c.type === 'text' ? c.value : '').join('') || '';
          // Detect ASCII art: box drawing chars, arrows, or multiple pipes/dashes
          const isAsciiArt = /[┌┐└┘├┤┬┴┼│─═║╔╗╚╝╠╣╦╩╬▶▼◀▲►◄↑↓←→⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏━]/.test(text) || 
            (text.includes('│') && text.includes('─')) ||
            (text.includes('|') && text.split('\n').length > 2) ||
            /[┌└][─━]+[┐┘]/.test(text);

          if (isAsciiArt) {
            return (
              <div className="my-6 p-4 bg-surface-3 rounded-xl border border-line-2 overflow-x-auto">
                <pre className="font-mono text-[13px] leading-[1.3] text-cyan-300/90 whitespace-pre">{children}</pre>
              </div>
            );
          }
          return <p className="text-fg-70 leading-relaxed mb-4 text-[15px]">{children}</p>;
        },
        table: ({children}) => (
          <div className="overflow-x-auto my-6 rounded-lg border border-line-2">
            <table className="w-full text-sm">{children}</table>
          </div>
        ),
        thead: ({children}) => (
          <thead className="bg-surface-2 border-b border-line-2">{children}</thead>
        ),
        th: ({children}) => (
          <th className="px-4 py-3 text-left text-xs font-semibold text-fg-80 uppercase tracking-wider">{children}</th>
        ),
        td: ({children}) => (
          <td className="px-4 py-3 text-fg-70 border-b border-line-1">{children}</td>
        ),
        tr: ({children}) => (
          <tr className="hover:bg-surface-1 transition-colors">{children}</tr>
        ),
        pre: ({children, node}) => {
          // Check if this pre contains a mermaid code block — if so, let the code component handle it
          const codeEl = (node?.children as Array<{ tagName?: string; properties?: { className?: string[] } }>)?.find(c => c.tagName === 'code')
          const codeLang = codeEl?.properties?.className?.find((c: string) => c.startsWith('language-'))
          if (codeLang === 'language-mermaid' || codeLang === 'language-sequence') {
            return <>{children}</>
          }
          return (
            <div className="my-6 p-4 bg-surface-3 rounded-xl border border-line-2 overflow-x-auto">
              <pre className="font-mono text-[13px] leading-[1.3] text-emerald-400/90 whitespace-pre">
                {children}
              </pre>
            </div>
          )
        },
        code: ({className, children}) => {
          const isBlock = className?.includes('language-');
          const isMermaid = className?.includes('language-mermaid') || className?.includes('language-sequence');
          if (isMermaid) {
            const chart = String(children).replace(/\n$/, '')
            return (
              <Suspense fallback={<div className="my-6 bg-elevated border border-line-2 rounded-xl p-4 text-xs text-fg-40">Loading…</div>}>
                <MermaidDiagram chart={chart} />
              </Suspense>
            )
          }
          if (isBlock) {
            return <code className="text-emerald-400">{children}</code>;
          }
          return <code className="bg-surface-3 px-1.5 py-0.5 rounded text-violet-300 text-sm font-mono">{children}</code>;
        },
        ul: ({children}) => (
          <ul className="list-disc list-inside space-y-2 text-fg-70 my-4 ml-2">{children}</ul>
        ),
        ol: ({children}) => (
          <ol className="list-decimal list-inside space-y-2 text-fg-70 my-4 ml-2">{children}</ol>
        ),
        li: ({children}) => (
          <li className="text-fg-70">{children}</li>
        ),
        hr: () => (
          <hr className="border-line-2 my-8" />
        ),
        blockquote: ({children}) => (
          <blockquote className="border-l-4 border-violet-500 pl-4 my-4 text-fg-60 italic">{children}</blockquote>
        ),
        strong: ({children}) => (
          <strong className="text-fg font-semibold">{children}</strong>
        ),
        a: ({href, children}) => (
          <a href={href} className="text-violet-400 hover:text-violet-300 underline" target="_blank" rel="noopener noreferrer">{children}</a>
        ),
      }}
    >
      {children}
    </ReactMarkdown>
  )
}
