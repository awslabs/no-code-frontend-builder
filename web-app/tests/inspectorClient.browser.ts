// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// The preview-side inspector client (template/frontend-template/
// ncfb-inspector.client.js) reports the page's colour scheme to the builder.
// The builder captures screenshots in the scheme the preview is showing, so
// it needs the CURRENT scheme as soon as it subscribes, not only later flips:
// a project whose settings say "dark" but whose index.html loads light would
// otherwise be captured dark.

import assert from 'node:assert/strict'
import fs from 'node:fs'
import http from 'node:http'
import { test } from 'node:test'

const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright')
const client = fs.readFileSync(new URL('../../template/frontend-template/ncfb-inspector.client.js', import.meta.url), 'utf8')

function serve(html: string): Promise<{ server: http.Server; url: string }> {
  return new Promise(resolve => {
    const server = http.createServer((_req, res) => { res.setHeader('Content-Type', 'text/html'); res.end(html) })
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address() as { port: number }
      resolve({ server, url: `http://127.0.0.1:${port}/` })
    })
  })
}

test('inspector client: reports the current scheme on subscribe, then each flip', { timeout: 60_000 }, async () => {
  const browser = await chromium.launch()
  try {
    for (const initial of ['light', 'dark'] as const) {
      const { server, url } = await serve(`<!doctype html><html${initial === 'dark' ? ' class="dark"' : ''}><body><h1>App</h1><script>${client}</script></body></html>`)
      const page = await browser.newPage()
      await page.setContent(`<!doctype html><html><body><iframe src="${url}"></iframe><script>
        window.got = []
        addEventListener('message', e => { if (e.data && e.data.type === 'ncfb:theme-changed') window.got.push(e.data.dark) })
      </script></body></html>`)
      const frame = page.frames().find((f: { url(): string }) => f.url() === url)!
      await frame.waitForLoadState()
      await page.evaluate(() => (document.querySelector('iframe') as HTMLIFrameElement).contentWindow!.postMessage({ type: 'ncfb:subscribe-routes' }, '*'))
      await page.waitForFunction(() => (window as unknown as { got: boolean[] }).got.length >= 1)
      assert.deepEqual(await page.evaluate(() => (window as unknown as { got: boolean[] }).got), [initial === 'dark'], `initial ${initial}`)
      await frame.evaluate(() => document.documentElement.classList.toggle('dark'))
      await page.waitForFunction(() => (window as unknown as { got: boolean[] }).got.length >= 2)
      assert.deepEqual(await page.evaluate(() => (window as unknown as { got: boolean[] }).got), [initial === 'dark', initial !== 'dark'])
      await page.close()
      server.close()
    }
  } finally {
    await browser.close()
  }
})

test('inspector client: Escape cancels, Enter and blur each commit exactly once', { timeout: 60_000 }, async () => {
  const browser = await chromium.launch()
  const { server, url } = await serve(`<!doctype html><h1 data-ncfb-loc="src/App.tsx:1:1" data-ncfb-text="children">Original</h1><script>${client}</script>`)
  try {
    const page = await browser.newPage()
    await page.setContent(`<iframe src="${url}"></iframe><script>
      window.replies = []
      addEventListener('message', e => {
        if (e.source === document.querySelector('iframe').contentWindow &&
            ['ncfb:text-edited', 'ncfb:text-edit-cancelled'].includes(e.data?.type)) window.replies.push(e.data)
      })
    </script>`)
    const heading = page.frameLocator('iframe').locator('h1')
    const post = (message: Record<string, string>) => page.evaluate((data: Record<string, string>) =>
      document.querySelector('iframe')!.contentWindow!.postMessage(data, '*'), message)
    await post({ type: 'ncfb:enable' })
    let original = 'Original'
    for (const action of ['Escape', 'Enter', 'blur']) {
      await page.evaluate(() => { (window as unknown as { replies: unknown[] }).replies.length = 0 })
      await post({ type: 'ncfb:edit-text', loc: 'src/App.tsx:1:1', nonce: action })
      await page.frameLocator('iframe').locator('h1[contenteditable]').waitFor()
      const draft = `Draft ${action}`
      await heading.fill(draft)
      if (action === 'blur') await heading.blur()
      else await heading.press(action)
      // The route reply is sent after any messages queued by the key/blur handler.
      const replies = await page.evaluate(() => new Promise<unknown[]>(resolve => {
        const preview = document.querySelector('iframe')!.contentWindow!
        const onMessage = (e: MessageEvent) => {
          if (e.source !== preview || e.data?.type !== 'ncfb:route-changed') return
          window.removeEventListener('message', onMessage)
          resolve((window as unknown as { replies: unknown[] }).replies)
        }
        window.addEventListener('message', onMessage)
        preview.postMessage({ type: 'ncfb:subscribe-routes' }, '*')
      }))
      if (action === 'Escape') {
        assert.deepEqual(replies, [{ type: 'ncfb:text-edit-cancelled' }])
      } else {
        assert.deepEqual(replies, [{ type: 'ncfb:text-edited', loc: 'src/App.tsx:1:1', kind: 'children', old: original, new: draft, nonce: action }])
        original = draft
      }
      assert.equal(await heading.textContent(), original)
      assert.equal(await heading.getAttribute('contenteditable'), null)
    }
  } finally {
    await browser.close()
    server.close()
  }
})
