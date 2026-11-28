// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { buildFailurePresentation } from '../src/lib/buildFailure.ts'
import { readSseStream } from '../src/lib/sse.ts'

const quota = 'Error: -32603: The monthly usage limit has been reached. (Request ID: example-request)'
const exit = (tail: string) => `Kiro exited with code 1: ${tail} \u2014 the build did not complete`

// Mirror the two SSE fields useBuildSession writes into the build log.
async function streamedFailure(output: string[], error: string) {
  const events = [...output.map(text => ({ type: 'output', text })), { error }]
  const response = new Response(events.map(event => `data: ${JSON.stringify(event)}\n\n`).join(''))
  const logs: string[] = []
  await readSseStream<{ type?: string; text?: string; error?: string }>(response, event => {
    if (event.type === 'output' && event.text) logs.push(event.text)
    if (event.error) logs.push(`Error: ${event.error}`)
  })
  return buildFailurePresentation(logs)
}

test('CLI quota output echoed in the terminal build error becomes one actionable message', async () => {
  const failure = await streamedFailure([quota], exit(quota))
  assert.equal(failure.title, 'Kiro monthly usage limit reached')
  assert.match(failure.message, /after your Kiro allowance resets/)
  assert.equal(failure.backLabel, 'Back to project setup')
  assert.deepEqual(failure.details, [])
  assert.doesNotMatch(JSON.stringify(failure), /example-request|-32603|Try Again/)
})

test('a capped CLI tail still removes the full echo', async () => {
  const longLine = `${quota} ${'x'.repeat(300)}`
  const failure = await streamedFailure([longLine], exit(longLine.slice(0, 300)))
  assert.equal(failure.backLabel, 'Back to project setup')
  assert.deepEqual(failure.details, [])
})

test('different request IDs and CLI wrappers collapse only for the confirmed quota category', async () => {
  const unrelated = ['Error: -32603: Preview server closed unexpectedly', 'Error: Could not write a file']
  const tail = 'error: ACP prompt failed (-32603): The monthly usage limit has been reached. Request ID: example-two'
  const failure = await streamedFailure([...unrelated, quota], exit(tail))
  assert.equal(failure.backLabel, 'Back to project setup')
  assert.deepEqual(failure.details, unrelated)
})

for (const tail of [
  'Error: -32603: Temporary service interruption (Request ID: example-request)',
  'Error: -32603: Requested model is unavailable',
  'Error: -32603: Rate exceeded; try again later',
  'Error: -32602: The monthly usage limit has been reached',
  'Error: You are not logged in',
]) {
  test(`other CLI errors keep their original details and retry: ${tail}`, async () => {
    const failure = await streamedFailure([tail], exit(tail))
    assert.equal(failure.title, 'Build Failed')
    assert.equal(failure.backLabel, 'Try Again')
    assert.deepEqual(failure.details, [tail, `Error: ${exit(tail)}`])
  })
}

test('quota-like output does not mask a different terminal failure', async () => {
  for (const error of ['Project already exists', 'the build stream ended unexpectedly', exit('Error: Timeout')]) {
    const failure = await streamedFailure([quota], error)
    assert.equal(failure.backLabel, 'Try Again')
    assert.deepEqual(failure.details, [quota, `Error: ${error}`])
  }
})
