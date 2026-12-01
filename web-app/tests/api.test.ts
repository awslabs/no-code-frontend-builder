// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import assert from 'node:assert/strict'
import { afterEach, test } from 'node:test'
import { ApiError, api, downloadFromApi, errorMessage } from '../src/lib/api.ts'

const BASE = 'http://test.invalid/api'

type Call = { url: string; init: RequestInit | undefined }

// Replace global fetch with a stub that records the call and returns the
// given response. Restored after every test.
const realFetch = globalThis.fetch
const calls: Call[] = []
const stubFetch = (response: Response | (() => Response)) => {
  globalThis.fetch = (async (input: string | URL | Request, init?: RequestInit) => {
    calls.push({ url: String(input), init })
    return typeof response === 'function' ? response() : response
  }) as typeof fetch
}
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
const text = (body: string, status = 200) => new Response(body, { status })

afterEach(() => {
  globalThis.fetch = realFetch
  calls.length = 0
})

test('errorMessage prefers the payload error and falls back otherwise', () => {
  assert.equal(errorMessage({ error: 'Nope' }, 'fallback'), 'Nope')
  assert.equal(errorMessage({ error: '' }, 'fallback'), 'fallback')
  assert.equal(errorMessage({}, 'fallback'), 'fallback')
  assert.equal(errorMessage(null, 'fallback'), 'fallback')
  assert.equal(errorMessage(undefined, 'fallback'), 'fallback')
  assert.equal(errorMessage('a string body', 'fallback'), 'fallback')
})

test('ApiError keeps the plain Error name so stringified messages are unchanged', () => {
  const error = new ApiError('Boom', 500, { error: 'Boom' })
  assert.equal(String(error), 'Error: Boom')
  assert.equal(error.status, 500)
  assert.deepEqual(error.body, { error: 'Boom' })
  assert.ok(error instanceof Error)
})

test('generation capabilities accept only the documented response shape', async () => {
  const signal = new AbortController().signal
  for (const body of [null, {}, { v3: 'true', version: '3.0' }, { v3: true }, { v3: true, version: 3 }]) {
    stubFetch(json(body))
    assert.equal((await api.kiro.engineCapabilities(BASE, signal)).v3, false)
  }
  stubFetch(json({ v3: true, version: '3.0' }))
  assert.deepEqual(await api.kiro.engineCapabilities(BASE, signal), { v3: true, version: '3.0' })
  assert.equal(calls.at(-1)?.url, `${BASE}/kiro/engine-capabilities`)
  assert.equal(calls.at(-1)?.init?.signal, signal)
  stubFetch(json({ v3: true, version: '3.0' }, 503))
  await assert.rejects(api.kiro.engineCapabilities(BASE, signal), ApiError)
})

test('legacy app settings default to V2; engine choices save only to app settings', async () => {
  stubFetch(json({ settings: { model: '' }, options: {} }))
  assert.equal((await api.settings.getApp(BASE)).settings.generation_engine, 'v2')
  stubFetch(json({ settings: { generation_engine: 'v3' } }))
  assert.equal((await api.settings.saveApp(BASE, { generation_engine: 'v3' })).generation_engine, 'v3')
  assert.equal(calls.at(-1)?.url, `${BASE}/settings`)
  assert.equal(calls.at(-1)?.init?.body, '{"generation_engine":"v3"}')
})

test('engine capability reasons are optional nonblank strings, never coerced', async () => {
  const signal = new AbortController().signal
  const unavailable = { v3: false, version: null }
  for (const reason of [undefined, null, false, 42, {}, ['unreadable'], '   ']) {
    stubFetch(json({ ...unavailable, reason }))
    assert.deepEqual(await api.kiro.engineCapabilities(BASE, signal), unavailable)
  }
  const reason = 'The default agent configuration could not be read.'
  stubFetch(json({ ...unavailable, reason }))
  assert.deepEqual(await api.kiro.engineCapabilities(BASE, signal), { ...unavailable, reason })
})

test('throwing endpoints: a non-2xx with a JSON error body throws that message', async () => {
  stubFetch(json({ error: 'Settings are locked' }, 409))
  await assert.rejects(api.settings.getApp(BASE), (error: unknown) => {
    assert.ok(error instanceof ApiError)
    assert.equal(error.message, 'Settings are locked')
    assert.equal(error.status, 409)
    assert.deepEqual(error.body, { error: 'Settings are locked' })
    return true
  })
  assert.equal(calls[0].url, `${BASE}/settings`)
})

test('throwing endpoints: a non-2xx with a non-JSON body throws HTTP <status>', async () => {
  stubFetch(text('<html>Bad Gateway</html>', 502))
  await assert.rejects(api.settings.getApp(BASE), (error: unknown) => {
    assert.ok(error instanceof ApiError)
    assert.equal(error.message, 'HTTP 502')
    assert.deepEqual(error.body, {})
    return true
  })
})

test('throwing endpoints: a 2xx unwraps the payload and sends JSON with the right verb', async () => {
  const settings = { version: 1, model: 'x' }
  stubFetch(json({ settings }))
  const saved = await api.settings.saveProject(BASE, 'proj', { model: 'x' })
  assert.deepEqual(saved, { settings, directory_token: null })
  assert.equal(calls[0].url, `${BASE}/projects/proj/settings`)
  assert.equal(calls[0].init?.method, 'PUT')
  assert.deepEqual(calls[0].init?.headers, { 'Content-Type': 'application/json' })
  assert.equal(calls[0].init?.body, JSON.stringify({ model: 'x' }))
})

test('project settings come with the directory token of the folder they were read from', async () => {
  const settings = { version: 1, model: 'x' }
  stubFetch(json({ settings, directory_token: 'token-a' }))
  assert.deepEqual(await api.settings.getProject(BASE, 'proj'), { settings, directory_token: 'token-a' })
  stubFetch(json({ settings, directory_token: 'token-a' }))
  const saved = await api.settings.saveProject(BASE, 'proj', { tool_trust: 'all_tools', directory_token: 'token-a' })
  assert.deepEqual(saved, { settings, directory_token: 'token-a' })
  assert.equal(calls.at(-1)?.init?.body, JSON.stringify({ tool_trust: 'all_tools', directory_token: 'token-a' }))
})

test('starters keep their own status-based message and do not read a failed body', async () => {
  stubFetch(text('not json at all', 503))
  await assert.rejects(api.starters.list(BASE), (error: unknown) => {
    assert.ok(error instanceof ApiError)
    assert.equal(error.message, 'Failed to load starters (503)')
    return true
  })
  stubFetch(json({ starters: [{ id: 'a' }] }))
  assert.deepEqual(await api.starters.list(BASE), [{ id: 'a' }])
  stubFetch(json({ starter: { id: 'a b' } }))
  assert.deepEqual(await api.starters.get(BASE, 'a b'), { id: 'a b' })
  assert.equal(calls.at(-1)?.url, `${BASE}/starters/a%20b`)
})

test('JsonResult endpoints parse the body whatever the status and never throw on non-2xx', async () => {
  stubFetch(json({ error: 'still running', status: 'partial' }, 500))
  const result = await api.projects.delete(BASE, 'proj')
  assert.equal(result.ok, false)
  assert.equal(result.status, 500)
  assert.deepEqual(result.data, { error: 'still running', status: 'partial' })
  assert.equal(calls[0].init?.method, 'DELETE')
})

test('JsonResult endpoints reject on a non-JSON body exactly like response.json()', async () => {
  stubFetch(text('<html>oops</html>', 200))
  await assert.rejects(api.projects.list(BASE), SyntaxError)
})

test('OkResult endpoints do not touch the body of a non-2xx response', async () => {
  // A body that would throw if parsed proves it was never read.
  stubFetch(text('definitely not json', 500))
  const result = await api.kiro.ideStatus(BASE)
  assert.equal(result.ok, false)
  assert.equal(result.status, 500)
  assert.ok(!('data' in result))
  stubFetch(json({ installed: true }))
  const ok = await api.kiro.ideStatus(BASE)
  assert.ok(ok.ok && ok.data.installed === true)
})

test('streaming endpoints hand back the Response untouched, with body and signal', async () => {
  const response = new Response('data: {}\n', { status: 200 })
  stubFetch(response)
  const controller = new AbortController()
  const returned = await api.chat.stream(BASE, 'proj', { message: 'hi', new_thread: false }, controller.signal)
  assert.equal(returned, response)
  assert.equal(calls[0].url, `${BASE}/projects/proj/chat`)
  assert.equal(calls[0].init?.signal, controller.signal)
  assert.equal(calls[0].init?.body, JSON.stringify({ message: 'hi', new_thread: false }))
})

test('path encoding: file paths are encoded per segment, query values fully', async () => {
  stubFetch(() => json({}))
  await api.files.get(BASE, 'proj', 'src/a b/c#d.tsx')
  assert.equal(calls[0].url, `${BASE}/projects/proj/files/src/a%20b/c%23d.tsx`)
  await api.source.context(BASE, 'proj', 'src/x y.tsx', 12, new AbortController().signal)
  assert.equal(calls[1].url, `${BASE}/projects/proj/source/context?file=src%2Fx%20y.tsx&line=12`)
})

// --- downloadFromApi ---------------------------------------------------------
//
// Exports used an <a download> pointing at the API. That cannot show progress
// or a non-2xx body, and Electron quietly drops a slow download navigation, so
// a slow export "did nothing". The helper fetches, checks the status, and
// hands the blob to a caller-supplied saver.

test('downloadFromApi saves the blob under the given filename on a 2xx', async () => {
  stubFetch(new Response(new Blob(['PK\u0003\u0004zip-bytes']), { status: 200, headers: { 'Content-Type': 'application/zip' } }))
  const saved: { name: string; size: number }[] = []
  await downloadFromApi(BASE, '/projects/proj/export-zip', 'proj.zip', {
    save: async (blob, name) => { saved.push({ name, size: blob.size }) },
  })
  assert.equal(calls[0].url, `${BASE}/projects/proj/export-zip`)
  assert.deepEqual(saved, [{ name: 'proj.zip', size: 13 }])
})

test('downloadFromApi throws the backend error message on a non-2xx and saves nothing', async () => {
  stubFetch(json({ error: 'Failed to export project: disk full' }, 500))
  const saved: string[] = []
  await assert.rejects(
    downloadFromApi(BASE, '/projects/proj/export-zip', 'x.zip', { save: async (_b, name) => { saved.push(name) } }),
    (e: unknown) => e instanceof ApiError && e.status === 500 && e.message === 'Failed to export project: disk full',
  )
  assert.deepEqual(saved, [])
})

test('downloadFromApi falls back to the HTTP status when the error body is not JSON', async () => {
  stubFetch(text('<html>Bad gateway</html>', 502))
  await assert.rejects(
    downloadFromApi(BASE, '/projects/proj/export-zip', 'x.zip', { save: async () => {} }),
    (e: unknown) => e instanceof ApiError && e.message === 'HTTP 502',
  )
})

test('downloadFromApi aborts after the timeout', async () => {
  globalThis.fetch = ((_input: string | URL | Request, init?: RequestInit) => new Promise<Response>((_, reject) => {
    init?.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))
  })) as typeof fetch
  await assert.rejects(
    downloadFromApi(BASE, '/projects/proj/export-zip', 'x.zip', { save: async () => {}, timeoutMs: 20 }),
    (e: unknown) => e instanceof Error && /timed out/.test(e.message),
  )
})

test('screenshots.uploadReferenceImage POSTs the image and description', async () => {
  stubFetch(json({ reference: { filename: 'abc.png', description: 'd', added_at: 't' }, count: 1 }))
  const { data } = await api.screenshots.uploadReferenceImage(
    BASE, 'proj', { image: 'data:image/png;base64,AAA', description: 'd' })
  assert.equal(data.count, 1)
  assert.equal(calls[0].url, `${BASE}/projects/proj/reference-images`)
  assert.equal(calls[0].init?.method, 'POST')
  assert.equal(calls[0].init?.body, JSON.stringify({ image: 'data:image/png;base64,AAA', description: 'd' }))
})

test('screenshots.deleteReferenceImage DELETEs by filename', async () => {
  stubFetch(json({ status: 'deleted', count: 0 }))
  const { data } = await api.screenshots.deleteReferenceImage(BASE, 'proj', 'abc.png')
  assert.equal(data.status, 'deleted')
  assert.equal(calls[0].url, `${BASE}/projects/proj/reference-images/abc.png`)
  assert.equal(calls[0].init?.method, 'DELETE')
})
