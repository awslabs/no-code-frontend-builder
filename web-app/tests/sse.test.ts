// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { readSseStream } from '../src/lib/sse.ts'

const encoder = new TextEncoder()

const streamOf = (...chunks: (string | Uint8Array)[]) =>
  new ReadableStream({
    start(c) {
      for (const chunk of chunks) {
        c.enqueue(typeof chunk === 'string' ? encoder.encode(chunk) : chunk)
      }
      c.close()
    },
  })

const collect = async (body: ReadableStream, options?: Parameters<typeof readSseStream>[2]) => {
  const events: unknown[] = []
  await readSseStream(new Response(body), e => { events.push(e) }, options)
  return events
}

test('parses an event split across chunk boundaries', async () => {
  const line = 'data: {"status":"complete","text":"hello"}\n'
  const events = await collect(streamOf(line.slice(0, 13), line.slice(13)))
  assert.deepEqual(events, [{ status: 'complete', text: 'hello' }])
})

test('decodes a multi-byte UTF-8 character split across chunks', async () => {
  const bytes = encoder.encode('data: {"text":"caf\u00e9 \u2713"}\n')
  // Split inside the two-byte "é" sequence
  const splitAt = 19
  const events = await collect(streamOf(bytes.slice(0, splitAt), bytes.slice(splitAt)))
  assert.deepEqual(events, [{ text: 'caf\u00e9 \u2713' }])
})

test('dispatches multiple events arriving in one chunk, in order', async () => {
  const events = await collect(streamOf('data: {"n":1}\ndata: {"n":2}\n\ndata: {"n":3}\n'))
  assert.deepEqual(events, [{ n: 1 }, { n: 2 }, { n: 3 }])
})

test('drops a trailing event without a final newline by default', async () => {
  const events = await collect(streamOf('data: {"n":1}\ndata: {"n":2}'))
  assert.deepEqual(events, [{ n: 1 }])
})

test('routes a trailing event without a final newline to onTrailingEvent', async () => {
  const events: unknown[] = []
  const trailing: unknown[] = []
  await readSseStream(
    new Response(streamOf('data: {"n":1}\ndata: {"n":2}')),
    e => { events.push(e) },
    { onTrailingEvent: e => { trailing.push(e) } },
  )
  assert.deepEqual(events, [{ n: 1 }])
  assert.deepEqual(trailing, [{ n: 2 }])
})

test('skips lines with malformed JSON and keeps streaming', async () => {
  const events = await collect(streamOf('data: {broken\ndata: {"ok":true}\ndata: also broken\n'))
  assert.deepEqual(events, [{ ok: true }])
})

test('ignores non-data lines (comments, ids, blank separators)', async () => {
  const events = await collect(streamOf(': comment\nid: 7\nevent: message\n\ndata: {"ok":true}\n\n'))
  assert.deepEqual(events, [{ ok: true }])
})

test('is a no-op for a response without a body', async () => {
  await readSseStream(new Response(null, { status: 204 }), () => assert.fail('unexpected event'))
})

test('an aborted signal stops dispatch and cancels a pending reader', async () => {
  // Already-aborted signal: nothing is read or dispatched
  const aborted = new AbortController()
  aborted.abort()
  await readSseStream(new Response('data: {"n":1}\n'), () => assert.fail('unexpected event'), { signal: aborted.signal })

  // Abort while a read is pending: the reader is cancelled and queued events
  // are not delivered
  let cancelled = false
  const controller = new AbortController()
  const pending = readSseStream(
    new Response(new ReadableStream({ cancel() { cancelled = true } })),
    () => assert.fail('unexpected event'),
    { signal: controller.signal },
  )
  controller.abort()
  await pending
  assert.equal(cancelled, true)
})

test('abort between chunks stops later events from dispatching', async () => {
  const controller = new AbortController()
  const events: unknown[] = []
  await readSseStream(
    new Response(streamOf('data: {"n":1}\n', 'data: {"n":2}\n')),
    e => {
      events.push(e)
      controller.abort()
    },
    { signal: controller.signal },
  )
  assert.deepEqual(events, [{ n: 1 }])
})

test('a throwing handler skips that event and continues by default', async () => {
  const events: unknown[] = []
  await readSseStream(new Response(streamOf('data: {"n":1}\ndata: {"n":2}\n')), e => {
    if ((e as { n: number }).n === 1) throw new Error('handler bug')
    events.push(e)
  })
  assert.deepEqual(events, [{ n: 2 }])
})

test('rethrowEventErrors propagates handler exceptions to the caller', async () => {
  await assert.rejects(
    readSseStream(
      new Response('data: {"n":1}\n'),
      () => { throw new Error('handler bug') },
      { rethrowEventErrors: true },
    ),
    /handler bug/,
  )
})

test('a stream that errors mid-read rejects the returned promise', async () => {
  let pulls = 0
  const body = new ReadableStream({
    pull(c) {
      if (pulls++ === 0) c.enqueue(encoder.encode('data: {"n":1}\n'))
      else c.error(new Error('network down'))
    },
  })
  const events: unknown[] = []
  await assert.rejects(
    readSseStream(new Response(body), e => { events.push(e) }),
    /network down/,
  )
  assert.deepEqual(events, [{ n: 1 }])
})

test('awaits an async handler before dispatching the next event', async () => {
  const order: string[] = []
  await readSseStream(new Response(streamOf('data: {"n":1}\ndata: {"n":2}\n')), async e => {
    order.push(`start ${(e as { n: number }).n}`)
    await new Promise(resolve => setTimeout(resolve, 5))
    order.push(`end ${(e as { n: number }).n}`)
  })
  assert.deepEqual(order, ['start 1', 'end 1', 'start 2', 'end 2'])
})
