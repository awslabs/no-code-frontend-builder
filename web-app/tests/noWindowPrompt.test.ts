// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'

// Electron's renderer does not implement window.prompt(): the call throws
// "prompt() is not supported", so any handler that uses it to collect text
// dies silently in the packaged app while working in a browser. The
// reference-image description field used to be collected that way and lost
// every upload. Collect text with an inline field or a Dialog instead.

function walk(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap(e =>
    e.isDirectory() ? walk(join(dir, e.name)) : /\.(ts|tsx)$/.test(e.name) ? [join(dir, e.name)] : [])
}

function stripComments(source: string): string {
  return source
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .split('\n')
    .filter(line => !/^\s*\/\//.test(line))
    .join('\n')
}

// A bare `prompt(` call, or one reached through the global object. Local
// identifiers such as `load_prompt(` or `prompt` (the build prompt state) do
// not match: the bare form requires a non-identifier character before it.
const PROMPT_CALL = /(?:\b(?:window|globalThis|self)\s*\.\s*prompt\s*\(|(?:^|[^\w$.])prompt\s*\()/m

test('web-app source never calls window.prompt (unsupported in Electron)', () => {
  const files = walk('src')
  assert.ok(files.length > 50, `found ${files.length} files`)
  const offenders = files.filter(f => PROMPT_CALL.test(stripComments(readFileSync(f, 'utf8'))))
  assert.deepEqual(offenders, [])
})

test('the guard recognises every spelling of the call', () => {
  for (const snippet of ['window.prompt("x")', 'globalThis.prompt()', 'const d = prompt("x")', 'window\n  .prompt(']) {
    assert.ok(PROMPT_CALL.test(snippet), snippet)
  }
  for (const snippet of ['load_prompt("x")', 'const p = prompt', 'kiro.prompt(', 'buildPrompt(', '// window.prompt("x")']) {
    assert.equal(PROMPT_CALL.test(stripComments(snippet)), false, snippet)
  }
})
