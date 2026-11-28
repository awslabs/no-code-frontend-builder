// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// Who may frame a generated project's dev server. The ncfb-inspector plugin
// installs `Content-Security-Policy: frame-ancestors ...` on every response
// (template/frontend-template/ncfb-inspector.mjs). The packaged renderer is a
// file:// document, the source-development renderer is a loopback Vite app;
// nothing else may put the preview in an <iframe>, or the ncfb-* clients'
// "trust window.parent" gate would be satisfied by a hostile page.

import assert from 'node:assert/strict'
import fs from 'node:fs'
import http from 'node:http'
import os from 'node:os'
import path from 'node:path'
import { test } from 'node:test'
import { pathToFileURL } from 'node:url'
import { applyFrameHeaders, FRAME_ANCESTORS } from '../../template/frontend-template/ncfb-inspector.mjs'

const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright')

type Server = http.Server & { url: string }

function serve(host: string, html: string, headers: Record<string, string> = {}): Promise<Server> {
  return new Promise(resolve => {
    const server = http.createServer((_req, res) => {
      for (const [k, v] of Object.entries(headers)) res.setHeader(k, v)
      res.setHeader('Content-Type', 'text/html')
      res.end(html)
    }) as Server
    server.listen(0, host, () => {
      const address = server.address() as { port: number }
      server.url = `http://${host}:${address.port}/`
      resolve(server)
    })
  })
}

test('applyFrameHeaders drops X-Frame-Options and installs frame-ancestors without clobbering an existing CSP', () => {
  assert.deepEqual(applyFrameHeaders({ 'X-Frame-Options': 'ALLOWALL' }), { 'Content-Security-Policy': FRAME_ANCESTORS })
  assert.deepEqual(applyFrameHeaders({ 'x-frame-options': 'DENY', Other: '1' }), { Other: '1', 'Content-Security-Policy': FRAME_ANCESTORS })
  assert.deepEqual(applyFrameHeaders({ 'Content-Security-Policy': "default-src 'self'" }),
    { 'Content-Security-Policy': `default-src 'self'; ${FRAME_ANCESTORS}` })
  const own = { 'content-security-policy': "frame-ancestors 'none'" }
  assert.deepEqual(applyFrameHeaders({ ...own }), own, 'a project that already decides framing is left alone')
})

test('preview frame-ancestors policy', { timeout: 60_000 }, async t => {
  // The "preview": a server that sends exactly the header the plugin installs.
  const preview = await serve('127.0.0.1', '<h1 id="child">preview</h1>', applyFrameHeaders({ 'X-Frame-Options': 'ALLOWALL' }))
  const framer = `<!doctype html><iframe id="f" src="${preview.url}"></iframe>`
  // evil.test resolves to loopback so the "foreign" parent needs no network,
  // but its origin is not localhost/127.0.0.1 and so is outside the allowlist.
  const browser = await chromium.launch({ headless: true, args: ['--host-resolver-rules=MAP evil.test 127.0.0.1'] })
  t.after(async () => { await browser.close(); preview.close() })

  // Did the iframe's document actually load? Chromium leaves a blocked frame
  // at about:blank-equivalent with no reachable document; a loaded frame has
  // our heading.
  const framedChildLoaded = async (parentUrl: string) => {
    const page = await browser.newPage()
    const blocked: string[] = []
    page.on('console', (m: { text(): string }) => { if (/frame-ancestors|Refused to (frame|display)/i.test(m.text())) blocked.push(m.text()) })
    await page.goto(parentUrl)
    await page.waitForTimeout(800)
    const frame = page.frames().find((f: { url(): string }) => f.url() === preview.url)
    let loaded = false
    if (frame) {
      loaded = await frame.evaluate(() => Boolean(document.getElementById('child'))).catch(() => false)
    }
    await page.close()
    return { loaded, blocked }
  }

  await t.test('a file:// parent (the packaged Electron renderer) may frame the preview', async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'ncfb-framing-'))
    const file = path.join(dir, 'renderer.html')
    fs.writeFileSync(file, framer)
    try {
      const { loaded, blocked } = await framedChildLoaded(pathToFileURL(file).toString())
      assert.equal(loaded, true)
      assert.deepEqual(blocked, [])
    } finally {
      fs.rmSync(dir, { recursive: true, force: true })
    }
  })

  await t.test('a loopback http parent (the source-development renderer) may frame the preview', async () => {
    const parent = await serve('127.0.0.1', framer)
    try {
      const { loaded, blocked } = await framedChildLoaded(parent.url)
      assert.equal(loaded, true)
      assert.deepEqual(blocked, [])
    } finally {
      parent.close()
    }
  })

  await t.test('a parent on any other origin is refused', async () => {
    const parent = await serve('127.0.0.1', framer)
    const foreignUrl = parent.url.replace('127.0.0.1', 'evil.test')
    try {
      const { loaded, blocked } = await framedChildLoaded(foreignUrl)
      assert.equal(loaded, false)
      assert.ok(blocked.some(m => /frame-ancestors|Refused to (frame|display)/i.test(m)),
        `Chromium reports the frame-ancestors refusal on the console: ${JSON.stringify(blocked)}`)
    } finally {
      parent.close()
    }
  })
})
