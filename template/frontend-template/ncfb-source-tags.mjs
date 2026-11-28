// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * No-Code Frontend Builder — JSX Source Tags
 *
 * A Vite plugin that stamps every JSX opening element in the project's own
 * source with `data-ncfb-loc="rel/path.tsx:line:col"` so the inspector can
 * point at exact source locations, and `data-ncfb-text="children|placeholder"`
 * on elements whose visible text is a plain string literal (safe to edit in
 * place without a model run).
 *
 * Only active in serve mode — `vite build` and ZIP export never contain these
 * attributes. Runs before @vitejs/plugin-react (enforce: 'pre') so it sees
 * untransformed JSX.
 */

import path from 'node:path'
import { parse } from '@babel/parser'
import MagicString from 'magic-string'

const SOURCE_RE = /\.[jt]sx$/

export default function ncfbSourceTags() {
  let root = process.cwd()

  return {
    name: 'ncfb-source-tags',
    apply: 'serve',
    enforce: 'pre',

    configResolved(config) {
      root = config.root
    },

    transform(code, id) {
      const [file] = id.split('?')
      if (!SOURCE_RE.test(file)) return null
      if (file.includes('/node_modules/')) return null
      const rel = path.relative(root, file).split(path.sep).join('/')
      if (rel.startsWith('..')) return null

      let ast
      try {
        ast = parse(code, {
          sourceType: 'module',
          plugins: ['jsx', 'typescript'],
          errorRecovery: true,
        })
      } catch {
        return null
      }

      const s = new MagicString(code)
      let changed = false

      walk(ast.program, (node) => {
        if (node.type !== 'JSXElement') return
        const open = node.openingElement
        if (!open || !open.loc || !open.name) return
        if (open.name.type === 'JSXNamespacedName') return
        const alreadyTagged = open.attributes.some(
          (a) => a.type === 'JSXAttribute' && a.name && a.name.name === 'data-ncfb-loc',
        )
        if (alreadyTagged) return

        const { line, column } = open.loc.start
        const attrs = [` data-ncfb-loc="${rel}:${line}:${column}"`]
        const textKind = literalTextKind(node, open)
        if (textKind) attrs.push(` data-ncfb-text="${textKind}"`)

        // TSX type arguments belong to the tag name, before any JSX attributes.
        s.appendLeft((open.typeParameters ?? open.name).end, attrs.join(''))
        changed = true
      })

      if (!changed) return null
      return { code: s.toString(), map: s.generateMap({ hires: true, source: file }) }
    },
  }
}

/**
 * 'children'    — every child is JSXText and the trimmed text is non-empty
 * 'placeholder' — <input>/<textarea> with a string-literal placeholder attribute
 * null          — anything else (expressions, nested elements, no text)
 */
function literalTextKind(node, open) {
  const children = node.children || []
  if (children.length > 0 && children.every((c) => c.type === 'JSXText')) {
    const text = children.map((c) => c.value).join('').trim()
    if (text) return 'children'
  }
  const tag = open.name.type === 'JSXIdentifier' ? open.name.name : ''
  if (tag === 'input' || tag === 'textarea') {
    const ph = open.attributes.find(
      (a) => a.type === 'JSXAttribute' && a.name && a.name.name === 'placeholder',
    )
    if (ph && ph.value && ph.value.type === 'StringLiteral' && ph.value.value.trim()) {
      return 'placeholder'
    }
  }
  return null
}

/** Minimal AST walker — visits every node object in traversal order. */
function walk(node, visit) {
  if (!node || typeof node.type !== 'string') return
  visit(node)
  for (const key of Object.keys(node)) {
    if (key === 'loc' || key === 'start' || key === 'end' || key === 'extra') continue
    const value = node[key]
    if (Array.isArray(value)) {
      for (const item of value) walk(item, visit)
    } else if (value && typeof value.type === 'string') {
      walk(value, visit)
    }
  }
}
