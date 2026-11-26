// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { buildNotification, previewUnavailable, startFailureMessage, streamWarning } from '../src/lib/previewStatus.ts'
import { readSseStream } from '../src/lib/sse.ts'

type Event = { status?: string; type?: string; message?: string }

async function read(events: Event[]) {
  const response = new Response(events.map(event => `data: ${JSON.stringify(event)}\n\n`).join(''))
  const warnings: string[] = []
  let unavailable: string | null = null
  await readSseStream<Event>(response, event => {
    const warning = streamWarning(event)
    if (warning) warnings.push(warning)
    unavailable = previewUnavailable(event) ?? unavailable
  })
  return { warnings, unavailable }
}

test('both warning shapes are shown: the restart and first install send status, older events type', async () => {
  const { warnings } = await read([
    { status: 'warning', message: 'npm install failed with exit code 1: npm ERR! code ENOTFOUND' },
    { type: 'warning', message: 'older warning' },
    { status: 'restarting', message: 'Refreshing dev server...' },
  ])
  assert.deepEqual(warnings, ['npm install failed with exit code 1: npm ERR! code ENOTFOUND', 'older warning'])
})

test('an initial install failure followed by a working restart is not reported unavailable', async () => {
  const { warnings, unavailable } = await read([
    { status: 'warning', message: 'npm install failed' },
    { status: 'restarting' },
    { status: 'complete' },
  ])
  assert.equal(warnings.length, 1)
  assert.equal(unavailable, null)
  assert.equal(buildNotification('Demo', unavailable).title, '✨ Your app is ready!')
})

test('a preview that never came back is unavailable and never announced as ready', async () => {
  const { unavailable } = await read([
    { status: 'restarting' },
    { status: 'preview_unavailable', message: 'The preview server stopped (exit code 1) before it was ready.' },
    { status: 'complete' },
  ])
  assert.equal(unavailable, 'The preview server stopped (exit code 1) before it was ready.')
  const note = buildNotification('Demo', unavailable)
  assert.equal(note.title, 'Preview unavailable')
  assert.doesNotMatch(`${note.title} ${note.body}`, /ready/i)
  assert.equal(previewUnavailable({ status: 'preview_unavailable' }), 'The preview server could not start.')
})

test('a failed start request becomes panel text with its hint', () => {
  assert.equal(
    startFailureMessage({ error: 'npm install failed with exit code 1.', hint: 'Check your network connection.' }),
    'npm install failed with exit code 1. Check your network connection.',
  )
  assert.equal(startFailureMessage({}), 'The preview server could not start.')
  assert.equal(startFailureMessage(null), 'The preview server could not start.')
})
