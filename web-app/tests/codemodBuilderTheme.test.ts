// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// The codemod that moved the builder from hardcoded dark classes to theme
// tokens. It is re-runnable, so its mapping is pinned here.
import assert from 'node:assert/strict'
import { test } from 'node:test'
// @ts-expect-error plain ESM script without types
import { rewriteClasses, rewriteSource } from '../scripts/codemod-builder-theme.mjs'

test('foreground alpha steps become fg tokens; solid text-white becomes text-fg on plain surfaces', () => {
  assert.equal(rewriteClasses('text-white/40 hover:text-white/70'), 'text-fg-40 hover:text-fg-70')
  assert.equal(rewriteClasses('text-sm text-white'), 'text-sm text-fg')
  assert.equal(rewriteClasses('text-white/35 text-white/25'), 'text-fg-40 text-fg-30')
  assert.equal(rewriteClasses('placeholder:text-white/45'), 'placeholder:text-fg-45')
})

test('text-white stays literal on an accent background or gradient', () => {
  assert.equal(rewriteClasses('bg-violet-600 hover:bg-violet-500 text-white'), 'bg-violet-600 hover:bg-violet-500 text-white')
  assert.equal(rewriteClasses('bg-gradient-to-r from-violet-600 to-purple-600 text-white'), 'bg-gradient-to-r from-violet-600 to-purple-600 text-white')
  // …but alpha steps on that element still map (they are foreground tints).
  assert.equal(rewriteClasses('bg-amber-500 text-white border-white/10'), 'bg-amber-500 text-white border-line-2')
})

test('surfaces, lines, scrims and opaque hex backgrounds map to their tokens', () => {
  assert.equal(rewriteClasses('bg-white/[0.04] hover:bg-white/[0.06] border-white/10'), 'bg-surface-1 hover:bg-surface-2 border-line-2')
  assert.equal(rewriteClasses('bg-white/10 bg-white/5 border-white/5 border-white/20'), 'bg-surface-3 bg-surface-2 border-line-1 border-line-3')
  assert.equal(rewriteClasses('bg-black/60 bg-black/30 bg-[#161616] bg-[#1c1c1c] bg-[#222]'), 'bg-scrim bg-surface-3 bg-elevated bg-elevated bg-elevated')
  assert.equal(rewriteClasses('bg-[#1a1a1a]/95 border-[#2a2a2a]'), 'bg-elevated border-line-2')
})

test('opaque notices over the preview iframe keep their dark background', () => {
  // Decision: the iframe beneath has its own scheme, so these stay dark in both builder themes.
  assert.equal(rewriteClasses('bg-neutral-900/90 text-white/80'), 'bg-neutral-900/90 text-fg-80')
})

test('rewriteSource touches class strings in any quote style and leaves other strings alone', () => {
  const src = 'const a = "px-2 text-white/40"; const b = `flex ${x} border-white/10`; const c = \'bg-white/[0.06]\'; const d = "hello white world"'
  assert.equal(rewriteSource(src), 'const a = "px-2 text-fg-40"; const b = `flex ${x} border-line-2`; const c = \'bg-surface-2\'; const d = "hello white world"')
})

test('the codemod is idempotent', () => {
  const once = rewriteClasses('text-white text-white/40 bg-white/10 border-white/10 bg-[#1a1a1a]')
  assert.equal(rewriteClasses(once), once)
})

test('no builder component hardcodes a hex colour class (it would ignore the builder theme)', async () => {
  // The Code panel shipped with bg-[#101012]/bg-[#0d1117], which the codemod's
  // hex table did not cover, so it stayed black in light mode. Theme tokens
  // (bg-elevated, bg-background, fg-N, line-N) are the only way to colour chrome.
  const { readdirSync, readFileSync } = await import('node:fs')
  const { join } = await import('node:path')
  const root = new URL('../src', import.meta.url).pathname
  const offenders: string[] = []
  const walk = (dir: string) => {
    for (const e of readdirSync(dir, { withFileTypes: true })) {
      const p = join(dir, e.name)
      if (e.isDirectory()) walk(p)
      else if (p.endsWith('.tsx')) {
        readFileSync(p, 'utf8').split('\n').forEach((line, i) => {
          for (const m of line.matchAll(/\b(?:bg|text|border|from|via|to|ring)-\[#[0-9a-fA-F]{3,8}\]/g)) offenders.push(`${p.slice(root.length + 1)}:${i + 1} ${m[0]}`)
        })
      }
    }
  }
  walk(root)
  assert.deepEqual(offenders, [])
})
