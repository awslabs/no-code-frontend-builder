// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createInlineEditSession, isPreviewMessageSource, MAX_INLINE_TEXT_LENGTH, mintInlineEditNonce, parsePreviewMessage } from '../src/lib/previewMessages.ts'

const element = {
  type: 'ncfb:element-selected', selector: 'button', text: 'Hello', componentChain: 'App',
  loc: 'src/App.tsx:1:1', locIsAncestor: false, textKind: 'children', placeholder: '',
  rect: { top: -5, left: 2.5, width: 100, height: 30 },
}
const violation = { id: 'contrast', impact: 'serious', description: 'Contrast', help: 'Adjust colors', nodes: 2, targets: ['button'] }
const a11y = { type: 'ncfb:a11y-results', path: '/', score: 75, violations: [violation] }
const runtime = { type: 'ncfb:runtime-error', kind: 'error', message: 'Oops', stack: '', source: 'src/App.tsx', line: 1, col: 2, time: 123 }

test('requires both the active iframe WindowProxy and its nonopaque origin', () => {
  const source = {} as Window
  const sibling = {} as Window
  const event = { origin: 'http://localhost:3000', source }
  assert.equal(isPreviewMessageSource(event, 'http://localhost:3000/page', source), true)
  assert.equal(isPreviewMessageSource(event, 'http://localhost:3001', source), false)
  assert.equal(isPreviewMessageSource({ ...event, source: sibling }, 'http://localhost:3000', source), false)
  assert.equal(isPreviewMessageSource({ ...event, source: null }, 'http://localhost:3000', null), false)
  for (const url of [null, 'invalid', 'file:///preview.html', 'data:text/html,hello']) {
    assert.equal(isPreviewMessageSource({ ...event, origin: 'null' }, url, source), false)
  }
})

test('accepts plugin payloads and projects only validated fields', () => {
  assert.deepEqual(parsePreviewMessage({ ...element, unexpected: {} }), element)
  assert.deepEqual(parsePreviewMessage(a11y), { ...a11y, error: null })
  assert.deepEqual(parsePreviewMessage(runtime), runtime)
  assert.deepEqual(parsePreviewMessage({ type: 'ncfb:a11y-results', error: 'Unavailable' }), {
    type: 'ncfb:a11y-results', error: 'Unavailable', path: null, score: null, violations: [],
  })
  for (const message of [
    { type: 'ncfb:text-edited', loc: 'src/App.tsx:1:1', old: '', new: 'Hello' },
    { type: 'ncfb:text-edit-cancelled' }, { type: 'ncfb:text-edit-cancelled', reason: 'not-editable' },
    { type: 'ncfb:request-disable' }, { type: 'ncfb:route-changed', path: '/page' },
    { type: 'ncfb:theme-changed', dark: true }, { type: 'ncfb:theme-changed', dark: false },
    { type: 'ncfb:theme-applied', mode: 'dark', changed: false },
    { type: 'ncfb:theme-applied', mode: null, changed: true },
  ]) assert.ok(parsePreviewMessage(message))
})

test('rejects objects in primitive fields and oversized strings', () => {
  for (const raw of [null, false, 1, 'message', [], { type: 'unknown' }]) assert.equal(parsePreviewMessage(raw), null)
  for (const field of ['selector', 'text', 'componentChain', 'loc', 'placeholder']) {
    const limit = field === 'placeholder' ? 20_000 : 2000
    for (const bad of [{}, [], 42, true, 'x'.repeat(limit + 1)]) {
      assert.equal(parsePreviewMessage({ ...element, [field]: bad }), null, field)
    }
  }
  for (const patch of [{ locIsAncestor: 'false' }, { textKind: {} }, { rect: [] }]) {
    assert.equal(parsePreviewMessage({ ...element, ...patch }), null)
  }
  for (const field of ['loc', 'old', 'new']) {
    for (const bad of [{}, [], 42]) {
      assert.equal(parsePreviewMessage({ type: 'ncfb:text-edited', loc: 'src/A.tsx:1:1', old: 'a', new: 'b', [field]: bad }), null)
    }
  }
  for (const message of [
    { type: 'ncfb:text-edit-cancelled', reason: {} },
    { type: 'ncfb:text-edit-rejected' },
    { type: 'ncfb:text-edited', loc: 'x'.repeat(2001), old: 'a', new: 'b' },
    { type: 'ncfb:route-changed', path: {} },
    { type: 'ncfb:theme-changed', dark: 'yes' }, { type: 'ncfb:theme-changed' },
    { type: 'ncfb:route-changed', path: 'x'.repeat(2001) },
    { type: 'ncfb:theme-applied', mode: 'dark', changed: 'false' },
    { type: 'ncfb:theme-applied', mode: {}, changed: false },
  ]) assert.equal(parsePreviewMessage(message), null)
})

test('inline edits support 20,000 Unicode characters and reject excess with a bounded signal', () => {
  assert.equal(MAX_INLINE_TEXT_LENGTH, 20_000)
  const base = { type: 'ncfb:text-edited', loc: 'src/A.tsx:1:1', old: 'a', new: 'b' }
  for (const character of ['x', '\u{1f600}']) {
    for (const length of [2001, 20_000]) {
      const value = character.repeat(length)
      assert.deepEqual(parsePreviewMessage({ ...base, old: value, new: value }), { ...base, old: value, new: value, nonce: null })
      assert.ok(parsePreviewMessage({ ...element, placeholder: value }))
    }
    for (const field of ['old', 'new']) {
      assert.deepEqual(parsePreviewMessage({ ...base, [field]: character.repeat(20_001) }), {
        type: 'ncfb:text-edit-rejected',
      })
    }
    assert.equal(parsePreviewMessage({ ...element, placeholder: character.repeat(20_001) }), null)
  }
})

test('bounds geometry, scores, counts, locations, and timestamps to finite numbers', () => {
  for (const field of ['top', 'left', 'width', 'height']) {
    for (const bad of [NaN, Infinity, -Infinity, 1_000_001, '1', {}]) {
      assert.equal(parsePreviewMessage({ ...element, rect: { ...element.rect, [field]: bad } }), null)
    }
  }
  assert.equal(parsePreviewMessage({ ...element, rect: { ...element.rect, width: -1 } }), null)
  for (const score of [NaN, Infinity, -1, 101, '75', {}]) assert.equal(parsePreviewMessage({ ...a11y, score }), null)
  for (const field of ['line', 'col', 'time']) {
    for (const bad of [NaN, Infinity, -1, 1.5, '1', Number.MAX_SAFE_INTEGER]) {
      assert.equal(parsePreviewMessage({ ...runtime, [field]: bad }), null)
    }
  }
  for (const score of [0, 100]) assert.ok(parsePreviewMessage({ ...a11y, score }))
})

test('validates every accessibility array member and enforces collection limits', () => {
  for (const violations of [{}, [null], ['bad'], Array(1), Array(257).fill(violation)]) {
    assert.equal(parsePreviewMessage({ ...a11y, violations }), null)
  }
  for (const patch of [
    { id: {} }, { impact: [] }, { description: 1 }, { help: {} }, { nodes: NaN },
    { nodes: -1 }, { nodes: 0.5 }, { nodes: 1_000_001 }, { targets: {} },
    { targets: [null] }, { targets: [['nested-selector']] }, { targets: Array(1) },
    { targets: ['x'.repeat(2001)] }, { targets: Array(11).fill('button') },
  ]) assert.equal(parsePreviewMessage({ ...a11y, violations: [{ ...violation, ...patch }] }), null)
  assert.equal(parsePreviewMessage({ ...a11y, error: {} }), null)
  assert.equal(parsePreviewMessage({ ...a11y, path: {} }), null)
})

test('runtime text fields are strings with explicit limits', () => {
  for (const [field, limit] of Object.entries({ kind: 64, message: 2000, stack: 6000, source: 2000 })) {
    assert.ok(parsePreviewMessage({ ...runtime, [field]: 'x'.repeat(limit) }))
    for (const bad of [{}, [], 'x'.repeat(limit + 1)]) assert.equal(parsePreviewMessage({ ...runtime, [field]: bad }), null)
  }
})

test('ncfb:text-edited carries the echoed nonce and rejects malformed ones', () => {
  const base = { type: 'ncfb:text-edited', loc: 'src/A.tsx:1:1', old: 'a', new: 'b' }
  assert.deepEqual(parsePreviewMessage({ ...base, nonce: 'abc' }), { ...base, nonce: 'abc' })
  assert.deepEqual(parsePreviewMessage(base), { ...base, nonce: null })
  assert.equal(parsePreviewMessage({ ...base, nonce: 42 }), null)
  assert.equal(parsePreviewMessage({ ...base, nonce: 'x'.repeat(65) }), null)
})

test('an ncfb:text-edited reply is applied only when it correlates with the pending edit', () => {
  // Regression: the reply handler forwarded any
  // ncfb:text-edited from the preview straight into a source write, so any
  // script in the preview origin could rewrite the user's project text.
  let n = 0
  const session = createInlineEditSession(() => `nonce-${++n}`)
  assert.equal(session.pending(), false)
  // Unsolicited reply: no edit was started.
  assert.equal(session.consume({ loc: 'src/A.tsx:1:1', nonce: 'nonce-1' }), false)

  const nonce = session.begin('src/A.tsx:1:1')
  assert.equal(nonce, 'nonce-1')
  assert.equal(session.pending(), true)
  // Wrong loc, missing nonce, wrong nonce: all dropped and the edit stays pending.
  assert.equal(session.consume({ loc: 'src/Other.tsx:9:9', nonce }), false)
  assert.equal(session.consume({ loc: 'src/A.tsx:1:1', nonce: null }), false)
  assert.equal(session.consume({ loc: 'src/A.tsx:1:1', nonce: 'guess' }), false)
  assert.equal(session.pending(), true)
  // The genuine reply is applied exactly once.
  assert.equal(session.consume({ loc: 'src/A.tsx:1:1', nonce }), true)
  assert.equal(session.pending(), false)
  assert.equal(session.consume({ loc: 'src/A.tsx:1:1', nonce }), false, 'replay is dropped')

  // A new edit invalidates the old nonce; clear() drops a pending edit.
  const second = session.begin('src/B.tsx:2:2')
  assert.notEqual(second, nonce)
  assert.equal(session.consume({ loc: 'src/B.tsx:2:2', nonce }), false)
  session.clear()
  assert.equal(session.consume({ loc: 'src/B.tsx:2:2', nonce: second }), false)
})

test('nonces are 128-bit hex and unique', () => {
  const a = mintInlineEditNonce()
  const b = mintInlineEditNonce()
  assert.match(a, /^[0-9a-f]{32}$/)
  assert.notEqual(a, b)
})
