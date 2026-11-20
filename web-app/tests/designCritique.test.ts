// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { readCritiqueStream, parseSavedCritique, reviewedAgo, formatElapsed, type CritiqueFinding } from '../src/lib/designCritique.ts'

const finding: CritiqueFinding = { severity: 'high', category: 'layout', title: 'Spacing', description: '', file: '', fix: 'Add spacing' }
const complete = `data: ${JSON.stringify({ status: 'complete', findings: [finding] })}`
const unexpectedFindings = () => assert.fail('Unexpected findings')

test('reads chunked critique SSE, including a final line without a newline', async () => {
  const encoder = new TextEncoder()
  const stream = new ReadableStream({
    start(c) {
      c.enqueue(encoder.encode(complete.slice(0, 20)))
      c.enqueue(encoder.encode(complete.slice(20)))
      c.close()
    },
  })
  const results: CritiqueFinding[][] = []
  await readCritiqueStream(new Response(stream), new AbortController().signal, f => results.push(f), assert.fail)
  assert.deepEqual(results, [[finding]])
})

test('aborted old-project streams cannot deliver queued findings or errors', async () => {
  const controller = new AbortController()
  const response = new Response(`${complete}\ndata: {"error":"Old project"}\n`)
  const pending = readCritiqueStream(response, controller.signal, () => assert.fail('stale findings'), () => assert.fail('stale error'))
  controller.abort()
  await pending
  await readCritiqueStream(response, controller.signal, unexpectedFindings, assert.fail)
  const results: CritiqueFinding[][] = []
  await readCritiqueStream(new Response(complete), new AbortController().signal, f => results.push(f), assert.fail)
  assert.deepEqual(results, [[finding]])
})

test('cancels a pending reader and ignores malformed findings', async () => {
  let cancelled = false
  const controller = new AbortController()
  const pending = readCritiqueStream(new Response(new ReadableStream({
    cancel() { cancelled = true },
  })), controller.signal, unexpectedFindings, assert.fail)
  controller.abort()
  await pending
  assert.equal(cancelled, true)
  const errors: string[] = []
  await readCritiqueStream(
    new Response('data: null\ndata: {"status":"complete","findings":[null]}\ndata: {"error":"Problem"}\n'),
    new AbortController().signal, unexpectedFindings, e => errors.push(e),
  )
  assert.deepEqual(errors, ['Problem'])
  await assert.rejects(readCritiqueStream(new Response('', { status: 500 }), new AbortController().signal, unexpectedFindings, assert.fail), /HTTP 500/)
})

test('progress events report Kiro activity as text; completion carries the review time', async () => {
  const body = [
    { status: 'analyzing' },
    { status: 'progress', activity: 'Reading src/App.tsx' },
    { status: 'progress', activity: 42 },
    { status: 'progress', activity: 'x'.repeat(500) },
    { status: 'complete', findings: [finding], created_at: '2026-10-07T12:00:00Z' },
  ].map(e => `data: ${JSON.stringify(e)}\n`).join('')
  const activity: string[] = []
  const done: [CritiqueFinding[], string | null][] = []
  await readCritiqueStream(new Response(body), new AbortController().signal, (f, at) => done.push([f, at]), assert.fail, a => activity.push(a))
  assert.equal(activity.length, 2, 'a non-string activity is ignored')
  assert.equal(activity[0], 'Reading src/App.tsx')
  assert.ok(activity[1].length <= 160, 'long activity is truncated')
  assert.deepEqual(done, [[[finding], '2026-10-07T12:00:00Z']])
})

test('parseSavedCritique accepts a valid saved review and rejects anything else', () => {
  assert.deepEqual(parseSavedCritique({ findings: [finding], created_at: '2026-10-07T12:00:00Z' }), { findings: [finding], createdAt: '2026-10-07T12:00:00Z' })
  for (const bad of [null, {}, { findings: 'x', created_at: 'y' }, { findings: [finding] }, { findings: [{ title: 1 }], created_at: 'y' }, 'text']) {
    assert.equal(parseSavedCritique(bad), null)
  }
})

test('reviewedAgo is short and human', () => {
  const now = Date.parse('2026-10-07T12:00:00Z')
  assert.equal(reviewedAgo('2026-10-07T11:59:40Z', now), 'just now')
  assert.equal(reviewedAgo('2026-10-07T11:55:00Z', now), '5 min ago')
  assert.equal(reviewedAgo('2026-10-07T09:00:00Z', now), '3 h ago')
  assert.equal(reviewedAgo('2026-10-04T12:00:00Z', now), '3 days ago')
  assert.equal(reviewedAgo('not a date', now), null)
})

test('formatElapsed shows minutes and seconds', () => {
  assert.equal(formatElapsed(0), '0:00')
  assert.equal(formatElapsed(65_400), '1:05')
  assert.equal(formatElapsed(272_000), '4:32')
})
