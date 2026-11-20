#!/usr/bin/env node
// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Map the builder's hardcoded dark-palette Tailwind classes to the semantic
 * theme tokens defined in src/index.css, so the builder can render in a light
 * theme without per-element `dark:` overrides.
 *
 * The dark design's dominant idiom was "N% of white": `text-white/40` reads
 * as "40% foreground" on a dark surface, `bg-white/[0.06]` as a slightly
 * raised surface, `border-white/10` as a hairline. Each step maps to a token
 * whose light-theme value is the same step of near-black. The table below is
 * the whole mapping; it is deliberately mechanical so the result is auditable
 * and the script re-runnable after new dark-styled code lands.
 *
 * One judgement call is encoded: `text-white` (solid, no alpha) is foreground
 * on a plain surface but genuinely white on a coloured button or badge. The
 * script keeps it literal when the same className string carries an accent
 * background (bg-violet-600, bg-gradient-to-r, …); everything else becomes
 * `text-fg`. The hand review after a run is for the cases this heuristic
 * cannot see: a white icon whose coloured parent is a different element.
 *
 * Usage: node scripts/codemod-builder-theme.mjs [--check] [files…]
 *   default: rewrite every src/**\/*.tsx in place and print a summary
 *   --check: exit 1 if any file would change (for CI), change nothing
 */
import { readFileSync, writeFileSync, readdirSync, statSync } from 'node:fs'
import { join, relative } from 'node:path'

const ROOT = new URL('../src/', import.meta.url).pathname

// Alpha steps the design actually used → the token step they become.
// Keys are the Tailwind opacity suffix as written; `[0.04]` and `5` are both
// real spellings in this codebase.
const FG = {
  '90': 'fg-90', '85': 'fg-85', '80': 'fg-80', '70': 'fg-70', '60': 'fg-60',
  '50': 'fg-50', '45': 'fg-45', '40': 'fg-40', '35': 'fg-40', '30': 'fg-30',
  '25': 'fg-30', '20': 'fg-20',
}
const SURFACE = {
  '[0.02]': 'surface-1', '[0.03]': 'surface-1', '[0.04]': 'surface-1', '[0.05]': 'surface-2',
  '5': 'surface-2', '[0.06]': 'surface-2', '[0.08]': 'surface-2', '10': 'surface-3',
  '[0.12]': 'surface-4', '15': 'surface-4', '20': 'surface-5', '30': 'surface-5',
}
const LINE = {
  '5': 'line-1', '[0.06]': 'line-1', '[0.08]': 'line-2', '10': 'line-2', '[0.1]': 'line-2',
  '[0.12]': 'line-2', '15': 'line-3', '[0.15]': 'line-3', '20': 'line-3', '40': 'line-3',
}
// Opaque dark surfaces → the elevated/background tokens.
const HEX_BG = {
  '#0a0a0a': 'background', '#111': 'background', '#111111': 'background', '#141416': 'elevated',
  '#141414': 'elevated', '#161616': 'elevated', '#1a1a1a': 'elevated', '#1c1c1c': 'elevated',
  '#1c1c1f': 'elevated', '#1e1a2e': 'elevated', '#1e1e24': 'elevated', '#222': 'elevated',
  '#252525': 'surface-3', '#2a2a2a': 'surface-3', '#333': 'surface-4', '#3a3a3a': 'surface-4', '#444': 'surface-5',
}

// An accent background means `text-white` on this element is literally white.
const ACCENT_BG_RE = /\b(bg-(violet|purple|fuchsia|amber|red|rose|emerald|green|blue|indigo|cyan|sky|orange|pink|teal|lime|yellow)-\d+|bg-gradient-to-|from-(violet|purple|fuchsia|amber|red|rose|emerald|green|blue|indigo|cyan|sky|orange|pink)-\d+)/

// A bracketed alpha ends in `]`, which is not a word character, so the
// trailing boundary is "end of class" rather than \b.
const alphaRe = (prefix, color) => new RegExp(`\\b${prefix}-${color}/(\\[[0-9.]+\\]|[0-9]+)(?![\\w/\\]])`, 'g')

/** Rewrite one className string. */
export function rewriteClasses(cls) {
  let out = cls
  const literalWhite = ACCENT_BG_RE.test(cls)

  // Foreground alpha steps: text-white/N → text-fg-N; placeholder/fill/stroke likewise.
  for (const p of ['text', 'placeholder', 'fill', 'stroke']) {
    out = out.replace(alphaRe(p, 'white'), (m, a) => FG[a] ? `${p}-${FG[a]}` : m)
  }
  // Surfaces.
  for (const p of ['bg', 'from', 'to', 'via']) {
    out = out.replace(alphaRe(p, 'white'), (m, a) => SURFACE[a] ? `${p}-${SURFACE[a]}` : m)
  }
  // Lines.
  for (const p of ['border', 'divide', 'ring', 'outline']) {
    out = out.replace(alphaRe(p, 'white'), (m, a) => LINE[a] ? `${p}-${LINE[a]}` : m)
  }
  // Solid white text/icons: foreground unless on an accent.
  if (!literalWhite) {
    out = out.replace(/\btext-white\b(?!\/)/g, 'text-fg')
    out = out.replace(/\b(fill|stroke)-white\b(?!\/)/g, '$1-fg')
  }
  // Solid white surfaces/borders (rare): the elevated surface / strongest line.
  out = out.replace(/\bbg-white\b(?!\/)/g, 'bg-elevated')
  out = out.replace(/\bborder-white\b(?!\/)/g, 'border-line-3')
  out = out.replace(/\b(from|via)-white\b(?!\/)/g, '$1-elevated')
  // Black scrims and shadows: the scrim token (reads over either surface).
  out = out.replace(/\bbg-black\/(\d+)\b/g, (m, a) => Number(a) >= 50 ? 'bg-scrim' : 'bg-surface-3')
  out = out.replace(/\bbg-black\b(?!\/)/g, 'bg-background')
  out = out.replace(/\bshadow-black\/\d+\b/g, 'shadow-black/20')
  // Opaque hex surfaces.
  out = out.replace(/\b(bg|from|to)-\[(#[0-9a-fA-F]{3,6})\](\/\d+)?/g, (m, p, hex, alpha) => {
    const tok = HEX_BG[hex.toLowerCase()]
    return tok ? `${p}-${tok}` : m
  })
  out = out.replace(/\bborder-\[#2a2a2a\]/g, 'border-line-2')
  // Neutral/zinc one-offs.
  out = out.replace(/\bbg-neutral-900\/90\b/g, 'bg-neutral-900/90') // intentional: opaque notices over the iframe stay dark
  out = out.replace(/\bbg-zinc-900\b/g, 'bg-elevated')
  out = out.replace(/\bbg-zinc-800\/80\b/g, 'bg-surface-3')
  out = out.replace(/\btext-zinc-300\b/g, 'text-fg-80')
  out = out.replace(/\bborder-zinc-700(\/50)?\b/g, 'border-line-2')
  out = out.replace(/\btext-black\b/g, 'text-fg-solid')
  return out
}

/** Rewrite every className="…" / className={`…`} / className={'…'} occurrence, plus bare class strings in cn()/clsx() calls. */
export function rewriteSource(src) {
  // Any string literal that looks like a class list: we rewrite inside all
  // double-quoted, single-quoted and template strings. The patterns only
  // match our own class names, so touching non-class strings is harmless.
  // Work line by line: an apostrophe in JSX text ("don't") would otherwise
  // open a quote that swallows the rest of the file.
  return src.split('\n').map(line => line.replace(/(["'`])((?:\\.|(?!\1)[^\\])*)\1/g, (m, q, body) => {
    if (!/\b(text|bg|border|from|to|via|ring|divide|placeholder|shadow|fill|stroke|outline)-(white|black|zinc|neutral)\b|\b(bg|from|to|border)-\[#/.test(body)) return m
    return q + rewriteClasses(body) + q
  })).join('\n')
}

function* walk(dir) {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name)
    if (statSync(p).isDirectory()) yield* walk(p)
    else if (p.endsWith('.tsx')) yield p
  }
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const check = process.argv.includes('--check')
  const explicit = process.argv.slice(2).filter(a => !a.startsWith('--'))
  const files = explicit.length ? explicit : [...walk(ROOT)]
  let changed = 0
  for (const f of files) {
    const before = readFileSync(f, 'utf8')
    // Quotes nest inside template literals (`a ${x ? 'b' : 'c'}`), so one
    // pass may consume a string in a way that hides another; iterate to a
    // fixpoint. The mapping is idempotent, so this terminates.
    let after = before
    for (let i = 0; i < 5; i++) { const next = rewriteSource(after); if (next === after) break; after = next }
    if (after !== before) {
      changed++
      const n = before.split('\n').filter((l, i) => l !== after.split('\n')[i]).length
      console.log(`${check ? 'would change' : 'rewrote'} ${relative(process.cwd(), f)} (${n} lines)`)
      if (!check) writeFileSync(f, after)
    }
  }
  console.log(`${changed} file(s) ${check ? 'would change' : 'changed'}`)
  if (check && changed) process.exit(1)
}
