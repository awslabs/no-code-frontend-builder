// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// Browser regressions, run by `npm test` via `npm run test:browser`. Playwright is
// a pinned devDependency; PLAYWRIGHT_MODULE still overrides the import for an
// install outside this workspace.
// Uses a private ephemeral Vite server and mocked APIs; never starts or edits real projects.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createServer } from 'vite'
import { DEFAULT_SETTINGS, DEFAULT_SETTINGS_OPTIONS } from '../src/lib/settings.ts'
import { flowToSvg, layoutFlow, svgSize, svgToHtml } from '../src/lib/flowLayout.ts'
import type { Json } from '../src/lib/mockDataEditing.ts'

type Route = {
  request(): { method(): string; url(): string; postDataJSON(): { data: Json; items?: unknown } }
  fulfill(options: { status?: number; json?: unknown; body?: string; contentType?: string; headers?: Record<string, string> }): Promise<void>
}
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright')
const cors = { 'access-control-allow-origin': '*' }
const finding = { severity: 'high', category: 'layout', title: 'Project finding', description: '', file: '', fix: 'Adjust spacing' }
const sse = (title: string) => `data: ${JSON.stringify({ status: 'complete', findings: [{ ...finding, title }] })}\n\n`

test('generation engine is lazy, app-only and can always return to V2', async t => {
  const server = await createServer({ server: { host: '127.0.0.1', port: 0 } })
  await server.listen()
  t.after(() => server.close())
  const browser = await chromium.launch({ headless: true })
  t.after(() => browser.close())
  const page = await browser.newPage({ viewport: { width: 1100, height: 800 } })
  page.setDefaultTimeout(10_000)
  await page.addInitScript(() => localStorage.setItem('no-code-frontend-builder-tour-completed', 'true'))
  const original = { ...DEFAULT_SETTINGS, generation_engine: 'v2', model: 'fixture-model', effort: 'high',
    agent: 'builder', tool_trust: 'all_tools' as const }
  let stored = original
  const saves: (typeof original)[] = []
  const probes: Route[] = []
  await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
    const path = new URL(route.request().url()).pathname
    const json = (body: unknown) => route.fulfill({ json: body, headers: cors })
    if (route.request().method() === 'OPTIONS') {
      return route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
    }
    if (path.endsWith('/engine-capabilities')) { probes.push(route); return }
    if (path === '/api/settings' && route.request().method() === 'PUT') {
      stored = { ...stored, ...route.request().postDataJSON() }
      saves.push(stored)
      return json({ settings: stored })
    }
    if (path === '/api/settings') return json({ settings: stored, options: DEFAULT_SETTINGS_OPTIONS })
    if (path.endsWith('/agents')) return json({ agents: [{ name: 'builder', scope: 'Global' }] })
    if (path.endsWith('/models')) return json({ models: [{ model_name: 'fixture-model', rate_multiplier: 1 }] })
    if (path === '/api/projects') return json([{ id: 'shop', name: 'shop' }])
    if (path.endsWith('/start')) return json({ url: 'http://localhost:3300/shop' })
    if (path.endsWith('/history')) return json({ versions: [], current_version: null })
    if (path.endsWith('/settings')) return json({ settings: DEFAULT_SETTINGS })
    if (path.endsWith('/auth-status')) return json({ installed: true, logged_in: true })
    return json({ models: [], starters: [], design_systems: [], references: [], components: [], routes: [], screenshots: [] })
  })
  await page.route('http://localhost:3300/**', (route: Route) => route.fulfill({ contentType: 'text/html', body: '<main>Shop</main>' }))
  // The first navigation compiles the renderer on a cold shared runner.
  // Wait for the app itself, not for every page subresource to finish.
  await page.goto(server.resolvedUrls!.local[0], { waitUntil: 'domcontentloaded', timeout: 60_000 })
  const accept = page.getByRole('button', { name: 'I Understand and Accept' })
  await accept.waitFor({ timeout: 60_000 })
  await accept.click()
  assert.equal(probes.length, 0)
  const dialog = page.getByRole('dialog', { name: 'Default settings' })
  const toggle = dialog.getByRole('checkbox', { name: 'Use V3 for new projects' })
  const open = async () => {
    const request = page.waitForRequest('**/kiro/engine-capabilities')
    await page.getByRole('button', { name: 'Default settings' }).click()
    await request
    await dialog.waitFor()
  }
  const cancel = async () => {
    await dialog.getByRole('button', { name: 'Cancel' }).click()
    await dialog.waitFor({ state: 'detached' })
  }
  await open()
  assert.equal(await toggle.isDisabled(), true)
  await cancel()
  await open()
  await probes[1].fulfill({ status: 503, json: {}, headers: cors })
  await dialog.getByText('V3 is unavailable.').waitFor()
  await probes[0].fulfill({ json: { v3: true, version: '3.0' }, headers: cors })
  assert.equal(await toggle.isDisabled(), true)
  await cancel()

  await open()
  const reason = 'The installed CLI does not offer V3.'
  await probes[2].fulfill({ json: { v3: true, version: '3.0', reason }, headers: cors })
  await dialog.getByText(/V3 uses a dedicated files-only agent/).waitFor()
  assert.equal(await dialog.getByText(reason, { exact: false }).count(), 0)
  assert.equal(await toggle.isEnabled(), true)
  await toggle.focus()
  await toggle.press('Space')
  assert.equal(await toggle.isChecked(), true)
  const agent = dialog.getByRole('combobox', { name: 'Agent', exact: true })
  const allTools = dialog.getByRole('radio', { name: /All tools/ })
  assert.equal(await agent.isEnabled(), true)
  assert.equal(await agent.innerText(), 'builder')
  assert.equal(await allTools.isEnabled(), true)
  assert.equal(await allTools.isChecked(), true)
  await dialog.getByRole('button', { name: 'Save' }).click()
  await dialog.waitFor({ state: 'detached' })

  await open()
  await probes[3].fulfill({ json: { v3: true, version: '3.0' }, headers: cors })
  await dialog.getByText(/V3 uses a dedicated files-only agent/).waitFor()
  await agent.click()
  await page.getByRole('option', { name: 'Default agent' }).click()
  const restricted = dialog.getByRole('radio', { name: /Files and shell only/ })
  await restricted.check()
  await allTools.click()
  const confirmation = page.getByRole('dialog', { name: 'Turn on All tools (experimental)?' })
  await confirmation.getByRole('button', { name: 'Cancel' }).click()
  assert.equal(await restricted.isChecked(), true, 'V3 must not bypass the existing trust confirmation')
  assert.equal(await toggle.isChecked(), true)
  await cancel()

  await open()
  await probes[4].fulfill({ json: { v3: false, version: null, reason }, headers: cors })
  await dialog.getByText(`V3 is unavailable. ${reason} Uncheck to use V2.`, { exact: true }).waitFor()
  assert.equal(await toggle.isChecked(), true)
  assert.equal(await dialog.getByRole('button', { name: 'Save' }).isDisabled(), true)
  await toggle.uncheck()
  assert.equal(await dialog.getByRole('combobox', { name: 'Agent', exact: true }).isEnabled(), true)
  await dialog.getByRole('button', { name: 'Save' }).click()
  await dialog.waitFor({ state: 'detached' })
  assert.deepEqual(saves, [{ ...original, generation_engine: 'v3' }, original])

  await page.getByRole('button', { name: /^Projects/ }).click()
  await page.getByRole('button', { name: 'shop', exact: true }).click()
  await page.getByRole('button', { name: 'Project settings' }).click()
  const project = page.getByRole('dialog', { name: /^Project settings/ })
  await project.waitFor()
  assert.equal(await project.getByRole('checkbox', { name: /Use V3/ }).count(), 0)
  assert.equal(probes.length, 5)
})

test('screen-flow export keeps the return arrow and its label inside the captured image', async t => {
  const browser = await chromium.launch({ headless: true })
  t.after(() => browser.close())
  const page = await browser.newPage()
  const layout = layoutFlow([
    { path: '/', component: null, label: 'Home' },
    { path: '/dispatch', component: null, label: 'Dispatch' },
  ], [
    { from: '/', to: '/dispatch', label: 'View dispatch board' },
    { from: '/dispatch', to: '/', label: 'Back to packing bench' },
  ])
  const size = svgSize(layout, true)
  const html = svgToHtml(flowToSvg(layout, {}, { title: 'Screen flow' }))
  for (const viewport of [size, { width: size.width - 50, height: size.height - 35 }]) {
    await page.setViewportSize(viewport)
    await page.setContent(html)
    const bounds = await page.evaluate(() => {
      const arrow = document.querySelectorAll('path[marker-end]')[1]
      const label = Array.from(document.querySelectorAll('svg text')).find(el => el.textContent === 'Back to packing bench')!
      return [arrow, label].map(el => {
        const { x, y, right, bottom, width, height } = el.getBoundingClientRect()
        return { x, y, right, bottom, width, height }
      })
    })
    for (const [i, box] of bounds.entries()) {
      assert.ok(box.width > 0 && box.height > 0 && box.x >= 0 && box.y >= 0 &&
        box.right <= viewport.width && box.bottom < viewport.height,
      `return ${i ? 'label' : 'curve'} extends outside ${JSON.stringify(viewport)}: ${JSON.stringify(box)}`)
    }
  }
})

// All sequential subtests share this deadline, including the two-theme axe
// scans. Allow headroom for slower shared CI runners.
test('frontend browser regressions', { timeout: 600_000 }, async t => {
  const server = await createServer({ server: { host: '127.0.0.1', port: 0 } })
  await server.listen()
  t.after(() => server.close())
  const url = server.resolvedUrls!.local[0]
  const browser = await chromium.launch({ headless: true })
  t.after(() => browser.close())

  await t.test('exported diagrams fit a capture viewport smaller than the requested image', async subtest => {
    const page = await browser.newPage()
    const capture = await browser.newPage()
    subtest.after(async () => { await page.close(); await capture.close() })
    await page.route('**/__diagram-export-test', (route: Route) => route.fulfill({
      contentType: 'text/html', body: '<!doctype html><body></body>',
    }))
    await page.goto(new URL('__diagram-export-test', url).href)
    const jobs: { html: string; width: number; height: number }[] = await page.evaluate(async () => {
      const modulePath = '/src/lib/mermaidRender.ts'
      const { renderMermaidPngs } = await import(modulePath)
      const jobs: { html: string; width: number; height: number }[] = []
      await renderMermaidPngs([
        'flowchart TD\n  A[Browser] --> B[Main] --> C[App] --> D[Checklist]',
        'sequenceDiagram\n  participant Browser\n  participant Checklist\n  Browser->>Checklist: Load\n  Checklist-->>Browser: Return',
      ], 'dark', async (html: string, size: { width: number; height: number }) => {
        jobs.push({ html, ...size })
        return { success: true, data: 'fixture' }
      }, 'dark')
      return jobs
    })
    assert.equal(jobs.length, 2)
    for (const job of jobs) {
      await capture.setViewportSize({ width: Math.floor(job.width / 2), height: Math.floor(job.height / 3) })
      await capture.setContent(job.html)
      const fit = await capture.evaluate(() => {
        const svg = document.querySelector('svg')!
        const box = svg.viewBox.baseVal
        const transform = svg.getScreenCTM()!
        const first = new DOMPoint(box.x, box.y).matrixTransform(transform)
        const last = new DOMPoint(box.x + box.width, box.y + box.height).matrixTransform(transform)
        return {
          label: svg.textContent?.includes('Checklist'),
          visible: last.x > first.x && last.y > first.y && first.x >= -0.5 && first.y >= -0.5
            && last.x <= innerWidth + 0.5 && last.y <= innerHeight + 0.5,
          scrollbars: document.documentElement.scrollWidth > innerWidth || document.documentElement.scrollHeight > innerHeight,
        }
      })
      assert.deepEqual(fit, { label: true, visible: true, scrollbars: false })
    }
  })

  await t.test('diagram sanitizer preserves SVG and removes executable markup', async subtest => {
    const page = await browser.newPage()
    subtest.after(() => page.close())
    await page.route('**/__sanitizer-test', (route: Route) => route.fulfill({
      contentType: 'text/html', body: '<!doctype html><html><body><main></main></body></html>',
    }))
    await page.goto(new URL('__sanitizer-test', url).href)
    const result = await page.evaluate(async () => {
      const modulePath = '/node_modules/dompurify/dist/purify.es.mjs'
      const DOMPurify = (await import(modulePath)).default
      const source = '<svg xmlns="http://www.w3.org/2000/svg" onload="window.__sanitizerExecuted=true">'
        + '<script>window.__sanitizerExecuted=true</script>'
        + '<rect width="20" height="20" onclick="window.__sanitizerExecuted=true"></rect>'
        + '<a href="javascript:window.__sanitizerExecuted=true"><text>Safe label</text></a></svg>'
      const fragment = DOMPurify.sanitize(source, {
        USE_PROFILES: { html: true, svg: true, svgFilters: true },
        RETURN_DOM_FRAGMENT: true,
      })
      document.querySelector('main')!.replaceChildren(fragment)
      const exported = DOMPurify.sanitize(source, {
        USE_PROFILES: { svg: true, svgFilters: true },
      })
      return {
        rectangles: document.querySelectorAll('rect').length,
        label: document.querySelector('text')?.textContent,
        executableNodes: document.querySelectorAll('script, [onload], [onclick]').length,
        href: document.querySelector('a')?.getAttribute('href') ?? null,
        executed: (window as unknown as { __sanitizerExecuted?: boolean }).__sanitizerExecuted === true,
        exported,
      }
    })
    assert.equal(result.rectangles, 1)
    assert.equal(result.label, 'Safe label')
    assert.equal(result.executableNodes, 0)
    assert.equal(result.href, null)
    assert.equal(result.executed, false)
    assert.match(result.exported, /<rect/)
    assert.doesNotMatch(result.exported, /<script|onload=|onclick=|javascript:/)
  })

  await t.test('tree drafts, Enter/blur, focused Save, root values, and table parity', async subtest => {
    const page = await browser.newPage({ viewport: { width: 1100, height: 800 } })
    page.setDefaultTimeout(10_000)
    subtest.after(async () => {
      if (!page.isClosed()) {
        console.log('Data fixture errors:', errors, await page.locator('body').innerText())
        await page.screenshot({ path: '/tmp/frontend-review-data-failure.png' })
        await page.close()
      }
    })
    const errors: string[] = []
    page.on('pageerror', (error: Error) => errors.push(error.message))
    let data: Json = { nested: { count: 2, enabled: true }, text: 'hello' }
    let shape = 'object'
    const writes: Json[] = []
    await page.route('**/test-api/projects/**', async (route: Route) => {
      if (route.request().method() === 'PUT') {
        writes.push(route.request().postDataJSON().data)
        await route.fulfill({ json: { version: { version: 2 } } })
      } else if (route.request().url().endsWith('/mock-data')) {
        await route.fulfill({ json: { files: [{ path: 'sample.json', size: 100, rows: null, shape, editable: true }] } })
      } else await route.fulfill({ json: { data, shape } })
    })
    const html = await server.transformIndexHtml('/__review-test',
      '<html><body><div id="root"></div><script type="module" src="/tests/frontendFixture.ts"></script></body></html>')
    await page.route('**/__review-test', (route: Route) => route.fulfill({ contentType: 'text/html', body: html }))
    // Cold Vite transforms need more time than individual UI interactions.
    await page.goto(`${url}__review-test`, { timeout: 30_000 })
    const inputs = page.locator('input:not([type=file])')
    await inputs.first().waitFor()
    await inputs.nth(0).fill('-')
    await inputs.nth(0).pressSequentially('1.')
    assert.equal(await inputs.nth(0).inputValue(), '-1.')
    await inputs.nth(0).pressSequentially('5')
    await inputs.nth(0).press('Enter')
    assert.equal(await inputs.nth(0).inputValue(), '-1.5')
    await inputs.nth(1).fill('f')
    await inputs.nth(1).pressSequentially('alse')
    await inputs.nth(2).click()
    assert.equal(await inputs.nth(1).inputValue(), 'false')
    await inputs.nth(2).fill('changed while focused')
    await page.getByRole('button', { name: 'Save', exact: true }).click()
    await page.waitForFunction(() => !document.body.textContent?.includes('unsaved'))
    assert.deepEqual(writes.pop(), { nested: { count: -1.5, enabled: false }, text: 'changed while focused' })
    await page.setViewportSize({ width: 390, height: 844 })
    await inputs.nth(0).fill('-3.')
    await inputs.nth(0).pressSequentially('5')
    await page.getByRole('button', { name: 'Save', exact: true }).click()
    await page.waitForFunction(() => !document.body.textContent?.includes('unsaved'))
    assert.deepEqual(writes.pop(), { nested: { count: -3.5, enabled: false }, text: 'changed while focused' })
    await page.screenshot({ path: '/tmp/frontend-review-data-mobile.png' })
    await page.setViewportSize({ width: 1100, height: 800 })

    for (const [initial, draft, expected] of [[1, '-2.5', -2.5], [true, 'false', false], [null, 'hello', 'hello'], ['hello', '', null]] as const) {
      data = initial
      await page.evaluate((id: string) => window.dispatchEvent(new CustomEvent('mount-panel', { detail: id })), `root-${String(initial)}`)
      await inputs.first().waitFor()
      await inputs.first().fill(draft)
      // A programmatic click deliberately does not blur the input.
      await page.getByRole('button', { name: 'Save', exact: true }).evaluate((button: HTMLButtonElement) => button.click())
      await page.waitForFunction(() => !document.body.textContent?.includes('unsaved'))
      assert.equal(writes.pop(), expected)
    }
    data = [{ count: 1, enabled: true }]
    shape = 'table'
    await page.evaluate(() => window.dispatchEvent(new CustomEvent('mount-panel', { detail: 'table' })))
    await page.locator('table input').first().waitFor()
    await inputs.first().fill('1.')
    await inputs.first().pressSequentially('5')
    await page.getByRole('button', { name: 'Save', exact: true }).click()
    await page.waitForFunction(() => !document.body.textContent?.includes('unsaved'))
    assert.deepEqual(writes.pop(), [{ count: 1.5, enabled: true }])
    await page.screenshot({ path: '/tmp/frontend-review-data.png' })
    assert.deepEqual(errors, [])
    await page.close()
  })

  await t.test('App project switching, late critique preflight/response, and preview trust boundary', async subtest => {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
    page.setDefaultTimeout(10_000)
    subtest.after(async () => {
      if (!page.isClosed()) {
        console.log('App fixture errors:', errors, (await page.locator('body').innerText()).slice(0, 4000))
        await page.screenshot({ path: '/tmp/frontend-review-app-failure.png' })
        await page.close()
      }
    })
    const errors: string[] = []
    page.on('pageerror', (error: Error) => errors.push(error.message))
    await page.addInitScript(() => localStorage.setItem('no-code-frontend-builder-tour-completed', 'true'))
    const pending: { auth: Route | null; critique: Route | null } = { auth: null, critique: null }
    let delayAuth = false
    let delayCritique = false
    const critiques: string[] = []
    let textEdits = 0
    const versions = [1, 2].map(version => ({
      timestamp: `stamp-${version}`, version, kind: 'edit', message: 'Saved', created_at: '2026-01-01',
      files_modified: [], summary: null, rewind_of: null, is_current: version === 2,
    }))
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown) => route.fulfill({ json: body, headers: cors })
      if (route.request().method() === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path === '/api/projects') await json([{ id: 'alpha', name: 'alpha' }, { id: 'beta', name: 'beta' }])
      else if (path.endsWith('/settings')) await json({ settings: DEFAULT_SETTINGS, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path.endsWith('/start')) await json({ url: `http://localhost:3300/${path.split('/')[3]}` })
      else if (path.endsWith('/history')) await json({ versions, current_version: 2 })
      else if (path.endsWith('/preview')) await json({ url: 'http://localhost:3301/snapshot' })
      else if (path.endsWith('/auth-status')) {
        if (delayAuth) pending.auth = route
        else await json({ installed: true, logged_in: true })
      } else if (path.endsWith('/design-critique') && route.request().method() === 'GET') {
        await route.fulfill({ status: 404, json: { error: 'No review yet' }, headers: cors })
      } else if (path.endsWith('/design-critique')) {
        critiques.push(path)
        if (delayCritique) pending.critique = route
        else await route.fulfill({ body: sse(path.includes('/alpha/') ? 'Alpha finding' : 'Beta finding'), contentType: 'text/event-stream', headers: cors })
      } else if (path.endsWith('/source/text')) { textEdits++; await json({ status: 'ok' }) }
      else await json({ agents: [], starters: [], design_systems: [], routes: [], references: [], manualCount: 0 })
    })
    await page.route('http://localhost:330*/**', (route: Route) => route.fulfill({
      contentType: 'text/html',
      body: '<!doctype html><html><body><script>window.msgs=[];window.addEventListener("message",e=>{try{window.msgs.push(JSON.stringify(e.data))}catch{}})</script><h1>Preview fixture</h1><button>Example</button></body></html>',
    }))
    await page.goto(url)
    await page.getByRole('button', { name: 'I Understand and Accept' }).click()
    const open = async (name: string) => {
      if (await page.getByRole('button', { name, exact: true }).count() === 0) {
        await page.getByRole('button', { name: /^Projects/ }).click()
      }
      await page.getByRole('button', { name, exact: true }).click()
      await page.locator('iframe[title="Preview"]').waitFor()
    }
    const home = async () => {
      await page.getByTitle('Back to Home').click()
      await page.locator('iframe[title="Preview"]').waitFor({ state: 'detached' })
      await page.getByRole('button', { name: /^Projects/ }).waitFor()
    }
    await open('alpha')
    await page.getByRole('button', { name: /^Review/ }).click()
    await page.getByText('Alpha finding', { exact: true }).waitFor()
    await home()
    await open('beta')
    assert.equal(await page.getByRole('button', { name: 'Chat', exact: true }).getAttribute('class').then((c: string) => c.includes('bg-violet')), true)
    assert.equal(await page.getByText('Alpha finding', { exact: true }).count(), 0)
    await page.getByRole('button', { name: /^Review/ }).click()
    await page.getByText('Beta finding', { exact: true }).waitFor()

    delayCritique = true
    await page.getByRole('button', { name: 'Re-analyze' }).click()
    await page.waitForTimeout(100)
    assert.ok(pending.critique)
    await home()
    await open('alpha')
    delayCritique = false
    await pending.critique.fulfill({ body: sse('Stale beta'), contentType: 'text/event-stream', headers: cors })
    await page.waitForTimeout(100)
    assert.equal(await page.getByText('Stale beta', { exact: true }).count(), 0)
    delayAuth = true
    const before = critiques.length
    await page.getByRole('button', { name: /^Review/ }).click()
    await page.waitForTimeout(100)
    assert.ok(pending.auth)
    await home()
    await open('beta')
    delayAuth = false
    await pending.auth.fulfill({ json: { installed: true, logged_in: true }, headers: cors })
    await page.waitForTimeout(100)
    assert.equal(critiques.length, before)
    await page.getByRole('button', { name: /^Review/ }).click()
    await page.getByText('Beta finding', { exact: true }).waitFor()
    await page.getByRole('button', { name: 'Chat', exact: true }).click()

    const frame = () => page.frames().find((f: { url(): string }) => f.url().startsWith('http://localhost:330'))
    const send = (payload: unknown) => frame()!.evaluate((data: unknown) => parent.postMessage(data, '*'), payload)
    await page.getByRole('button', { name: 'Inspect elements', exact: true }).click()
    const element = {
      type: 'ncfb:element-selected', selector: 'button', text: 'Selected text', componentChain: 'Fixture',
      loc: 'src/App.tsx:1:1', textKind: 'children', locIsAncestor: false, placeholder: '',
      rect: { top: 30, left: 30, width: 100, height: 30 },
    }
    await send({ ...element, selector: {} })
    await send({ ...element, rect: { ...element.rect, width: Infinity } })
    await send({ type: 'ncfb:a11y-results', score: {}, violations: [null] })
    await send({ type: 'ncfb:runtime-error', message: {}, line: NaN })
    await send({ type: 'ncfb:text-edited', loc: 'src/App.tsx:1:1', old: {}, new: 'bad' })
    await page.waitForTimeout(100)
    assert.equal(textEdits, 0)
    assert.deepEqual(errors, [])
    await send(element)
    await page.getByText('Selected text', { exact: false }).first().waitFor()
    // A well-formed ncfb:text-edited that the user never started is dropped:
    // the preview cannot drive a source write on its own.
    await send({ type: 'ncfb:text-edited', loc: 'src/App.tsx:1:1', old: 'old', new: 'new' })
    await page.waitForTimeout(100)
    assert.equal(textEdits, 0)

    // Each legitimate edit starts from the "Edit text" button, which posts
    // ncfb:edit-text with a fresh nonce the preview echoes back.
    const startEdit = async () => {
      const before = await frame()!.evaluate(() => (window as unknown as { msgs: string[] }).msgs.length)
      await send(element)
      await page.getByRole('button', { name: 'Edit text', exact: true }).click()
      await frame()!.waitForFunction((n: number) => (window as unknown as { msgs: string[] }).msgs.length > n
        && (window as unknown as { msgs: string[] }).msgs.slice(n).some(m => m.includes('ncfb:edit-text')), before)
      return frame()!.evaluate((n: number) => {
        const msgs = (window as unknown as { msgs: string[] }).msgs.slice(n).map(m => JSON.parse(m) as { type: string; nonce?: string })
        return msgs.find(m => m.type === 'ncfb:edit-text')!.nonce!
      }, before)
    }

    let nonce = await startEdit()
    await send({ type: 'ncfb:text-edited', loc: 'src/App.tsx:1:1', old: 'old', new: 'new', nonce })
    await page.waitForTimeout(100)
    assert.equal(textEdits, 1)

    for (const length of [2001, 20_000]) {
      nonce = await startEdit()
      const saved = page.waitForRequest((request: { method(): string; url(): string; postDataJSON(): { new: string } }) =>
        request.method() === 'POST' && request.url().endsWith('/source/text') && request.postDataJSON().new.length === length)
      await send({ type: 'ncfb:text-edited', loc: 'src/App.tsx:1:1', old: 'old', new: 'x'.repeat(length), nonce })
      await saved
    }
    nonce = await startEdit()
    await frame()!.evaluate((n: string) => {
      const text = 'x'.repeat(20_001)
      document.querySelector('button')!.textContent = text
      parent.postMessage({ type: 'ncfb:text-edited', loc: 'src/App.tsx:1:1', old: 'Example', new: text, nonce: n }, '*')
    }, nonce)
    await page.getByText('Text edit failed: Text exceeds the 20,000-character inline-edit limit.', { exact: true }).waitFor()
    await frame()!.waitForFunction(() => document.querySelector('button')?.textContent === 'Example')
    assert.equal(textEdits, 3)

    await send({ type: 'ncfb:request-disable' })
    // Same-origin sibling frame must not be able to turn off inspection.
    await page.getByRole('button', { name: 'Inspect elements', exact: true }).click()
    await page.evaluate(() => {
      const sibling = document.createElement('iframe')
      sibling.id = 'sibling'
      sibling.src = 'http://localhost:3300/sibling'
      document.body.append(sibling)
    })
    await page.waitForTimeout(100)
    const sibling = page.frames().find((f: { url(): string }) => f.url().endsWith('/sibling'))
    await sibling!.evaluate(() => parent.postMessage({ type: 'ncfb:request-disable' }, '*'))
    assert.equal(await page.getByRole('button', { name: 'Exit inspector mode', exact: true }).count(), 1)
    await page.locator('#sibling').evaluate((el: HTMLElement) => el.remove())
    await send({ type: 'ncfb:request-disable' })
    await page.getByRole('button', { name: 'Inspect elements', exact: true }).waitFor()

    await page.getByTitle('Preview, compare, or rewind to an earlier version').click()
    await page.getByTitle('Preview v1 without changing the project').click()
    await page.waitForFunction(() => document.querySelector<HTMLIFrameElement>('iframe[title="Preview"]')?.src.includes(':3301'))
    assert.equal(await page.getByRole('button', { name: 'Inspect elements', exact: true }).isDisabled(), true)
    await send({ type: 'ncfb:text-edited', loc: 'src/App.tsx:1:1', old: 'old', new: 'snapshot edit' })
    await send({ type: 'ncfb:a11y-results', path: '/snapshot', score: 91, violations: [] })
    await page.waitForTimeout(100)
    assert.equal(textEdits, 3)
    await page.getByText('A11y: 91', { exact: true }).waitFor()
    // A delayed live-preview message has the same WindowProxy after navigation,
    // but the old origin must not replace the snapshot's diagnostics.
    await page.evaluate(() => window.dispatchEvent(new MessageEvent('message', {
      origin: 'http://localhost:3300',
      source: document.querySelector<HTMLIFrameElement>('iframe[title="Preview"]')!.contentWindow,
      data: { type: 'ncfb:a11y-results', score: 2, violations: [] },
    })))
    assert.equal(await page.getByText('A11y: 91', { exact: true }).count(), 1)
    assert.deepEqual(errors, [])
    await page.screenshot({ path: '/tmp/frontend-review-app.png' })
    await page.setViewportSize({ width: 390, height: 844 })
    await page.screenshot({ path: '/tmp/frontend-review-app-mobile.png' })
    assert.deepEqual(errors, [])
    await page.close()
  })

  await t.test('build session: background dialog, home pill, resume, and cancel', async subtest => {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
    page.setDefaultTimeout(10_000)
    subtest.after(async () => {
      if (!page.isClosed()) {
        console.log('Build fixture errors:', errors, (await page.locator('body').innerText()).slice(0, 4000))
        await page.screenshot({ path: '/tmp/frontend-review-build-failure.png' })
        await page.close()
      }
    })
    const errors: string[] = []
    page.on('pageerror', (error: Error) => errors.push(error.message))
    await page.addInitScript(() => {
      localStorage.setItem('no-code-frontend-builder-tour-completed', 'true')
      const fetch = window.fetch.bind(window)
      window.fetch = (input, init) => {
        if (!String(input).endsWith('/api/build/stream') || JSON.parse(String(init?.body)).name !== 'Late Cancel') {
          return fetch(input, init)
        }
        // Deliver the assigned ID but keep the body open until the real Cancel button aborts it.
        return Promise.resolve(new Response(new ReadableStream({
          start(controller) {
            const event = { status: 'preview_ready', url: 'http://localhost:3300/late', project_id: 'late-cancel' }
            controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(event)}\n\n`))
            init?.signal?.addEventListener('abort', () => {
              document.body.dataset.lateBuildAborted = 'true'
              controller.error(init.signal?.reason)
            }, { once: true })
          },
        }), { headers: { 'Content-Type': 'text/event-stream' } }))
      }
    })
    const stops: string[] = []
    const deletes: string[] = []
    const existing = Array.from({ length: 6 }, (_, i) => ({ id: `saved-${i}`, name: `Saved ${i}`, status: 'built' }))
    const bg = { id: 'bg-one', name: 'BgBuild One', status: 'building' }
    const partial = { id: 'late-cancel', name: 'Late Cancel', status: 'building' }
    let listBackground = false
    let cancelReads = 0
    let cancellingLate = false
    let listLivePartial = false
    let pendingBuild: Route | null = null
    const buildFailed: Promise<void> = new Promise(resolve => page.on('requestfailed', (request: { url(): string }) => {
      if (request.url().endsWith('/api/build/stream')) resolve()
    }))
    const buildSse = [
      { status: 'setup' },
      { type: 'step', message: 'Scaffolding project structure', status: 'building' },
      { status: 'preview_ready', url: 'http://localhost:3300/bg-one', project_id: 'bg-one' },
      { type: 'file_write', file: 'src/App.tsx' },
      { status: 'complete' },
    ].map(event => `data: ${JSON.stringify(event)}\n\n`).join('')
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown) => route.fulfill({ json: body, headers: cors })
      if (route.request().method() === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path === '/api/build/stream') pendingBuild = route
      else if (path.endsWith('/stop')) { stops.push(path); await json({ status: 'stopped' }) }
      else if (route.request().method() === 'DELETE') { deletes.push(path); await json({}) }
      else if (path === '/api/projects') {
        const saved = listBackground ? [bg, ...existing] : existing
        if (listLivePartial) await json([partial, ...saved])
        else if (cancellingLate && ++cancelReads <= 2) await json([partial, ...saved])
        else {
          if (cancellingLate) existing[0].name = 'Saved zero'
          await json(saved)
        }
      }
      else if (path.endsWith('/settings')) await json({ settings: DEFAULT_SETTINGS, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path.endsWith('/auth-status')) await json({ installed: true, logged_in: true })
      else if (path.endsWith('/history')) await json({ versions: [], current_version: null })
      else await json({ agents: [], starters: [], design_systems: [], routes: [], references: [], models: [], manualCount: 0 })
    })
    await page.route('http://localhost:330*/**', (route: Route) => route.fulfill({
      contentType: 'text/html',
      body: '<!doctype html><html><body><h1>Preview fixture</h1></body></html>',
    }))
    await page.goto(url)
    await page.getByRole('button', { name: 'I Understand and Accept' }).click()

    const startBuild = async (name: string) => {
      await page.getByPlaceholder(/dashboard that visualizes/).fill('A tiny test app')
      await page.getByRole('button', { name: /^Build/ }).click()
      await page.getByText('Name your project', { exact: true }).waitFor()
      await page.getByPlaceholder('My Awesome App').fill(name)
      await page.getByPlaceholder('My Awesome App').press('Enter')
    }

    // Send a build to the background: stream keeps running, pill mirrors it.
    await startBuild('BgBuild One')
    await page.getByText('Setting up your project...', { exact: true }).waitFor()
    listBackground = true
    await page.getByTitle('Back to Home').click()
    await page.getByText('Build in Progress', { exact: true }).waitFor()
    // Cancel keeps a project whose first version is saved (the backend's
    // final preview restart), so the dialog must not promise a discard.
    const inProgress = await page.getByRole('dialog', { name: 'Build in Progress' }).innerText()
    assert.match(inProgress, /Cancelling discards the project unless its first version is already saved\./)
    assert.doesNotMatch(inProgress, /cancel the build and discard it/)
    await page.getByRole('button', { name: 'Run in background' }).click()
    await page.getByText('Building in the background…', { exact: true }).waitFor()
    const sidebar = page.locator('[data-tour="projects"]')
    await sidebar.getByRole('button', { name: /^Projects\s*7$/ }).click()
    await sidebar.getByRole('button', { name: bg.name, exact: true }).waitFor()
    const buildRoute = pendingBuild as Route | null
    assert.ok(buildRoute, 'build stream request should still be pending')
    // Leaving the project must not abort the build stream or stop its server.
    bg.status = 'built'
    await buildRoute.fulfill({ body: buildSse, contentType: 'text/event-stream', headers: cors })
    pendingBuild = null
    await page.getByText('Ready — click to open', { exact: true }).waitFor()
    assert.deepEqual(stops, [])

    // Resuming opens the finished build with its preview.
    await page.getByRole('button', { name: 'Open background build BgBuild One' }).click()
    await page.waitForFunction(() => document.querySelector<HTMLIFrameElement>('iframe[title="Preview"]')?.src.includes('/bg-one'))
    assert.equal(await page.getByText('Ready — click to open', { exact: true }).count(), 0)
    await page.getByTitle('Back to Home').click()
    await page.getByPlaceholder(/dashboard that visualizes/).waitFor()
    // A normal (non-build) exit does stop the opened project's dev server.
    assert.deepEqual(stops, ['/api/projects/bg-one/stop'])

    // Cancelling a build aborts the stream (the backend deletes the partial
    // project when that happens) and must not issue a /stop of its own.
    // No ID received: a saved project with the requested name must survive.
    await startBuild(bg.name)
    await page.getByText('Setting up your project...', { exact: true }).waitFor()
    await page.getByTitle('Back to Home').click()
    await page.getByRole('button', { name: 'Cancel build' }).click()
    await buildFailed
    await page.getByPlaceholder(/dashboard that visualizes/).waitFor()
    assert.equal(await page.getByText('Building in the background…', { exact: true }).count(), 0)
    await sidebar.getByRole('button', { name: bg.name, exact: true }).waitFor()

    await startBuild(partial.name)
    await page.getByRole('heading', { name: 'Building Late Cancel ...' }).waitFor()
    await page.getByTitle('Back to Home').click()
    listLivePartial = true
    await page.getByRole('button', { name: 'Run in background' }).click()
    await sidebar.getByRole('button', { name: partial.name, exact: true }).waitFor()
    await page.getByRole('button', { name: 'Open background build Late Cancel' }).click()
    await page.getByRole('heading', { name: 'Building Late Cancel ...' }).waitFor()
    await page.getByTitle('Back to Home').click()
    listLivePartial = false
    cancellingLate = true
    const firstList = page.waitForResponse('**/api/projects')
    await page.getByRole('button', { name: 'Cancel build' }).click()
    assert.equal((await (await firstList).json())[0].id, partial.id)
    await page.waitForFunction(() => document.body.dataset.lateBuildAborted === 'true')
    await sidebar.getByRole('button', { name: 'View all projects' }).click()
    const dashboard = page.getByRole('main')
    // Only the post-cleanup snapshot has this updated sibling; a cached
    // seven-row list or permanent client-side exclusion is not a pass.
    await dashboard.getByRole('heading', { name: 'Saved zero' }).waitFor()
    await dashboard.getByText('7 projects', { exact: true }).waitFor()
    assert.ok(cancelReads >= 3, 'the list must be refreshed after the stale cleanup responses')
    await sidebar.getByRole('button', { name: /^Projects\s*7$/ }).waitFor()
    assert.equal(await sidebar.getByRole('button', { name: partial.name, exact: true }).count(), 0)
    assert.deepEqual((await dashboard.getByRole('heading', { level: 3 }).allTextContents()).sort(),
      [bg, ...existing].map(p => p.name).sort())

    // A subsequent build can reuse the discarded ID. Backgrounding it
    // must not inherit the earlier cancellation or hide the new project.
    await page.getByTitle('Home', { exact: true }).click()
    await startBuild('Late Cancel')
    await page.getByRole('heading', { name: 'Building Late Cancel ...' }).waitFor()
    await page.getByTitle('Back to Home').click()
    listLivePartial = true
    await page.getByRole('button', { name: 'Run in background' }).click()
    await sidebar.getByRole('button', { name: /^Projects\s*8$/ }).waitFor()
    await sidebar.getByRole('button', { name: partial.name, exact: true }).waitFor()
    assert.deepEqual(stops, ['/api/projects/bg-one/stop'])
    assert.deepEqual(deletes, [])
    assert.deepEqual(errors, [])
    await page.close()
  })

  await t.test('monthly quota: one actionable build error, back without resubmitting, transient retry unchanged', async subtest => {
    const page = await browser.newPage({ serviceWorkers: 'block' })
    page.setDefaultTimeout(10_000)
    subtest.after(() => page.close())
    await page.addInitScript(() => localStorage.setItem('no-code-frontend-builder-tour-completed', 'true'))

    const quota = 'Error: -32603: The monthly usage limit has been reached. (Request ID: fixture-quota-id)'
    const transient = 'Error: -32603: Temporary service interruption. (Request ID: fixture-transient-id)'
    let builds = 0
    // Only the Vite renderer gets real requests. The more specific API mock below takes precedence.
    const origin = new URL(url).origin
    await page.route((target: URL) => target.origin !== origin, (route: Route) => route.fulfill({ status: 403, body: '' }))
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown) => route.fulfill({ json: body, headers: cors })
      if (route.request().method() === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path === '/api/build/stream') {
        const line = ++builds === 1 ? quota : transient
        const events = [
          { status: 'building' },
          { type: 'output', text: line },
          { error: `Kiro exited with code 1: ${line} \u2014 the build did not complete` },
        ]
        await route.fulfill({ contentType: 'text/event-stream', headers: cors, body: events.map(e => `data: ${JSON.stringify(e)}\n\n`).join('') })
      } else if (path === '/api/projects') await json([])
      else if (path.endsWith('/settings')) await json({ settings: DEFAULT_SETTINGS, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path.endsWith('/auth-status')) await json({ installed: true, logged_in: true })
      else await json({ agents: [], starters: [], design_systems: [], models: [], manualCount: 0 })
    })

    await page.goto(url, { timeout: 30_000 })
    await page.getByRole('button', { name: 'I Understand and Accept' }).click()
    await page.getByPlaceholder(/dashboard that visualizes/).fill('A two-item checklist')
    await page.getByRole('button', { name: /^Build/ }).click()
    const name = page.getByPlaceholder('My Awesome App')
    const start = page.getByRole('button', { name: 'Start Building', exact: true })
    const retry = page.getByRole('button', { name: 'Try Again', exact: true })
    await name.fill('Quota Checklist')
    await start.click()

    const heading = page.getByRole('heading', { name: 'Kiro monthly usage limit reached', exact: true })
    await heading.waitFor()
    assert.equal(await heading.count(), 1)
    await page.getByText(/after your Kiro allowance resets/).waitFor()
    assert.doesNotMatch(await page.locator('body').innerText(), /-32603|request id|fixture-quota-id|the monthly usage limit has been reached|Kiro exited/i)
    assert.equal(await retry.count(), 0)
    await page.getByRole('button', { name: 'Back to project setup', exact: true }).click()
    await name.waitFor()
    assert.equal(await name.inputValue(), 'Quota Checklist')
    assert.equal(builds, 1, 'Back must not submit another build')

    await start.click()
    await page.getByRole('heading', { name: 'Build Failed', exact: true }).waitFor()
    await page.getByText(transient, { exact: true }).waitFor()
    await retry.click()
    await name.waitFor()
    assert.equal(await name.inputValue(), 'Quota Checklist')
    assert.equal(builds, 2, 'only the two explicit Start Building clicks submit')
  })

  await t.test('reference images: inline description replaces window.prompt and travels with the build', async subtest => {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
    page.setDefaultTimeout(10_000)
    subtest.after(async () => {
      if (!page.isClosed()) {
        console.log('Reference fixture errors:', errors, (await page.locator('body').innerText()).slice(0, 4000))
        await page.screenshot({ path: '/tmp/frontend-review-reference-failure.png' })
        await page.close()
      }
    })
    const errors: string[] = []
    page.on('pageerror', (error: Error) => errors.push(error.message))
    await page.addInitScript(() => {
      localStorage.setItem('no-code-frontend-builder-tour-completed', 'true')
      // Electron's renderer throws on prompt(); make the browser do the same so
      // this test fails the way the packaged app would.
      window.prompt = () => { throw new Error('prompt() is not supported.') }
    })
    const builds: { name: string; reference_images?: { image: string; description: string }[] }[] = []
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown) => route.fulfill({ json: body, headers: cors })
      if (route.request().method() === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path === '/api/build/stream') {
        builds.push(route.request().postDataJSON() as never)
        await route.fulfill({ body: `data: ${JSON.stringify({ error: 'fixture stops here' })}\n\n`, contentType: 'text/event-stream', headers: cors })
      } else if (path === '/api/projects') await json([])
      else if (path.endsWith('/settings')) await json({ settings: DEFAULT_SETTINGS, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path.endsWith('/auth-status')) await json({ installed: true, logged_in: true })
      else if (path.endsWith('/history')) await json({ versions: [], current_version: null })
      else await json({ agents: [], starters: [], design_systems: [], routes: [], references: [], models: [], manualCount: 0 })
    })
    await page.goto(url)
    await page.getByRole('button', { name: 'I Understand and Accept' }).click()
    await page.getByPlaceholder(/dashboard that visualizes/).fill('A tiny test app')
    await page.getByRole('button', { name: /^Build/ }).click()
    await page.getByText('Name your project', { exact: true }).waitFor()

    // A real (if plain) screenshot-sized PNG so the preview has something to scale.
    const png = await page.screenshot({ clip: { x: 0, y: 0, width: 640, height: 400 } })
    const pick = (name: string) => page.locator('input[type=file][accept="image/png,image/jpeg"]').setInputFiles({ name, mimeType: 'image/png', buffer: png })
    const description = page.getByPlaceholder(/Describe this image/)

    // Picking a file opens the inline field; nothing is added until it is described.
    await page.getByRole('button', { name: 'Add reference image' }).click()
    await pick('header.png')
    await description.waitFor()
    assert.equal(await page.getByRole('button', { name: 'Add reference image' }).count(), 0)
    assert.equal(await page.getByRole('button', { name: 'Add', exact: true }).isDisabled(), true)
    await description.fill('   ')
    assert.equal(await page.getByRole('button', { name: 'Add', exact: true }).isDisabled(), true)
    // The picked image is shown large enough to recognise while describing it.
    const preview = page.getByRole('img', { name: 'Preview of header.png' })
    await preview.waitFor()
    assert.ok(await preview.evaluate((img: HTMLImageElement) => img.complete && img.naturalWidth > 0), 'preview decoded')
    assert.ok((await preview.boundingBox())!.height >= 100, 'preview is a real preview, not an icon-sized chip')
    await description.fill('dashboard header mockup')
    await description.press('Enter')
    await page.getByText('dashboard header mockup', { exact: true }).waitFor()
    await page.getByRole('button', { name: 'Add reference image' }).waitFor()
    // Added images show as thumbnails that open full size.
    const thumb = page.getByRole('img', { name: 'dashboard header mockup' })
    assert.ok(await thumb.evaluate((img: HTMLImageElement) => img.complete && img.naturalWidth > 0), 'thumbnail decoded')
    assert.ok((await thumb.boundingBox())!.width >= 80, 'thumbnail is wider than the old 40px chip')
    await page.getByRole('button', { name: 'View reference image: dashboard header mockup' }).click()
    await page.getByRole('dialog').getByRole('img', { name: 'dashboard header mockup' }).waitFor()
    await page.keyboard.press('Escape')
    await page.getByRole('dialog').waitFor({ state: 'detached' })

    // Escape discards the picked file; the same file can be picked again.
    await pick('header.png')
    await description.waitFor()
    await description.fill('discarded')
    await description.press('Escape')
    await page.getByRole('button', { name: 'Add reference image' }).waitFor()
    assert.equal(await page.getByText('discarded', { exact: true }).count(), 0)
    await pick('header.png')
    await description.fill('sidebar sketch')
    await page.getByRole('button', { name: 'Add', exact: true }).click()
    await page.getByText('sidebar sketch', { exact: true }).waitFor()
    await page.getByRole('button', { name: 'Remove reference image: sidebar sketch' }).click()
    assert.equal(await page.getByText('sidebar sketch', { exact: true }).count(), 0)

    // The described image is sent with the build request as a data URL.
    await page.getByPlaceholder('My Awesome App').fill('Ref Build')
    await page.getByPlaceholder('My Awesome App').press('Enter')
    await page.getByText('Build Failed', { exact: true }).waitFor()
    assert.equal(builds.length, 1)
    assert.deepEqual(builds[0].reference_images?.map(r => ({ description: r.description, prefix: r.image.slice(0, 22) })),
      [{ description: 'dashboard header mockup', prefix: 'data:image/png;base64,' }])

    // The next naming screen starts without the previous project's images.
    await page.getByTitle('Back to Home').click()
    await page.getByPlaceholder(/dashboard that visualizes/).waitFor()
    await page.getByPlaceholder(/dashboard that visualizes/).fill('Another app')
    await page.getByRole('button', { name: /^Build/ }).click()
    await page.getByText('Name your project', { exact: true }).waitFor()
    assert.equal(await page.getByText('dashboard header mockup', { exact: true }).count(), 0)
    assert.deepEqual(errors, [])
    await page.close()
  })

  await t.test('debug logs: the download button fetches with the API token path and saves the file', async subtest => {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 }, acceptDownloads: true })
    page.setDefaultTimeout(10_000)
    subtest.after(async () => {
      if (!page.isClosed()) {
        console.log('Debug logs fixture errors:', errors, (await page.locator('body').innerText()).slice(0, 2000))
        await page.screenshot({ path: '/tmp/frontend-review-debuglogs-failure.png' })
        await page.close()
      }
    })
    const errors: string[] = []
    page.on('pageerror', (error: Error) => errors.push(error.message))
    await page.addInitScript(() => localStorage.setItem('no-code-frontend-builder-tour-completed', 'true'))
    let logStatus = 200
    const logRequests: string[] = []
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown) => route.fulfill({ json: body, headers: cors })
      if (route.request().method() === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path === '/api/logs/download') {
        logRequests.push(route.request().method())
        if (logStatus === 200) await route.fulfill({ body: '2026-10-12 [INFO] backend started\n', contentType: 'text/plain', headers: cors })
        else await route.fulfill({ status: logStatus, json: { error: 'No log file has been written yet' }, headers: cors })
      } else if (path === '/api/projects') await json([])
      else if (path.endsWith('/settings')) await json({ settings: DEFAULT_SETTINGS, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path.endsWith('/auth-status')) await json({ installed: true, logged_in: true })
      else await json({ agents: [], starters: [], design_systems: [], routes: [], references: [], models: [], manualCount: 0 })
    })
    await page.goto(url)
    await page.getByRole('button', { name: 'I Understand and Accept' }).click()
    // Debug mode is switched on from the naming screen, then stays on at Home.
    await page.getByPlaceholder(/dashboard that visualizes/).fill('A tiny test app')
    await page.getByRole('button', { name: /^Build/ }).click()
    await page.getByRole('button', { name: 'Enable Debug Mode' }).click()
    await page.getByTitle('Back to Home').click()
    await page.getByRole('heading', { name: 'What will you build ?' }).waitFor()

    // The button explains what the log is for and what it contains.
    await page.getByRole('button', { name: 'Download debug logs' }).hover()
    await page.getByRole('tooltip').getByText(/report a problem.*check it before you share it/).waitFor()

    const [download] = await Promise.all([
      page.waitForEvent('download'),
      page.getByRole('button', { name: 'Download debug logs' }).click(),
    ])
    assert.equal(download.suggestedFilename(), 'no-code-frontend-builder-build.log')
    const saved = await download.path()
    assert.equal((await import('node:fs')).readFileSync(saved, 'utf8'), '2026-10-12 [INFO] backend started\n')
    assert.deepEqual(logRequests, ['GET'])

    // A backend error is shown instead of silently doing nothing.
    logStatus = 404
    await page.getByRole('button', { name: 'Download debug logs' }).click()
    await page.getByRole('alert').getByText('Could not download logs: No log file has been written yet').waitFor()
    assert.deepEqual(errors, [])
    await page.close()
  })

  await t.test('chat composer: element chips, edit stream, Ask answers, and Make this change', async subtest => {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
    page.setDefaultTimeout(10_000)
    subtest.after(async () => {
      if (!page.isClosed()) {
        console.log('Chat fixture errors:', errors, (await page.locator('body').innerText()).slice(0, 4000))
        await page.screenshot({ path: '/tmp/frontend-review-chat-failure.png' })
        await page.close()
      }
    })
    const errors: string[] = []
    page.on('pageerror', (error: Error) => errors.push(error.message))
    await page.addInitScript(() => localStorage.setItem('no-code-frontend-builder-tour-completed', 'true'))
    const chatBodies: { message: string; new_thread: boolean; screenshot?: string }[] = []
    const askBodies: { message: string }[] = []
    const mockPropsRequests: string[] = []
    const chatSse = [
      { type: 'file_write', file: 'src/App.tsx' },
      { status: 'version', version: { version: 3, kind: 'edit' } },
      { status: 'complete', changed: true },
    ].map(event => `data: ${JSON.stringify(event)}\n\n`).join('')
    // A Build-mode question that changes no files: no version event, and the
    // complete event reports changed: false.
    const noChangeSse = [
      { type: 'output', text: 'The header uses the primary brand colour.' },
      { status: 'complete', changed: false },
    ].map(event => `data: ${JSON.stringify(event)}\n\n`).join('')
    const askSse = `data: ${JSON.stringify({ status: 'complete', answer: 'It uses React.' })}\n\n`
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown) => route.fulfill({ json: body, headers: cors })
      if (route.request().method() === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path === '/api/projects/alpha/chat') {
        const body = route.request().postDataJSON() as unknown as { message: string; new_thread: boolean }
        chatBodies.push(body)
        const sse = body.message.includes('Why is the header blue?') ? noChangeSse : chatSse
        await route.fulfill({ body: sse, contentType: 'text/event-stream', headers: cors })
      } else if (path === '/api/projects/alpha/ask') {
        askBodies.push(route.request().postDataJSON() as never)
        await route.fulfill({ body: askSse, contentType: 'text/event-stream', headers: cors })
      } else if (path === '/api/projects') await json([{ id: 'alpha', name: 'alpha' }])
      else if (path.endsWith('/settings')) await json({ settings: { ...DEFAULT_SETTINGS, model: 'claude-sonnet-5.5' }, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path === '/api/kiro/models') await json({ models: [{ model_name: 'claude-sonnet-5.5', model_id: 'claude-sonnet-5.5', description: '', rate_multiplier: 1.3 }] })
      else if (path.endsWith('/auth-status')) await json({ installed: true, logged_in: true })
      else if (path.endsWith('/start')) await json({ url: 'http://localhost:3300/alpha' })
      else if (path.endsWith('/history')) await json({ versions: [], current_version: null })
      else if (path.endsWith('/components')) await json({ components: [{ name: 'AppBar', file: 'src/components/AppBar.tsx' }] })
      else if (path.includes('/components/')) { mockPropsRequests.push(path); await json({ props: {} }) }
      else await json({ agents: [], starters: [], design_systems: [], routes: [], references: [], models: [], manualCount: 0 })
    })
    await page.route('http://localhost:330*/**', (route: Route) => route.fulfill({
      contentType: 'text/html',
      body: '<!doctype html><html><body><button>Example</button></body></html>',
    }))
    await page.goto(url)
    await page.getByRole('button', { name: 'I Understand and Accept' }).click()
    if (await page.getByRole('button', { name: 'alpha', exact: true }).count() === 0) {
      await page.getByRole('button', { name: /^Projects/ }).click()
    }
    await page.getByRole('button', { name: 'alpha', exact: true }).click()
    await page.locator('iframe[title="Preview"]').waitFor()

    // Model and effort selects: one size below the rest of the composer
    // (10px), and wide enough that their values are not cut off. The open
    // list keeps its own size.
    for (const [title, value] of [['Model for this project', 'claude-sonnet-5.5 · 1.3x'], ['Effort for this project', 'Default effort']]) {
      const trigger = page.getByTitle(title, { exact: true })
      await trigger.getByText(value, { exact: true }).waitFor()
      const fit = await trigger.evaluate((el: Element) => {
        const v = el.querySelector('[data-slot="select-value"]') as HTMLElement
        return { size: getComputedStyle(el).fontSize, cut: v.scrollWidth > v.clientWidth }
      })
      assert.deepEqual(fit, { size: '10px', cut: false }, `${title} trigger`)
    }
    await page.getByTitle('Model for this project', { exact: true }).click()
    const option = page.getByRole('option', { name: 'claude-sonnet-5.5 · 1.3x' })
    assert.equal(await option.evaluate((el: Element) => getComputedStyle(el).fontSize), '14px', 'list items keep their size')
    await page.keyboard.press('Escape')

    // Attach an element as a chip via the inspector comment box.
    await page.getByRole('button', { name: 'Inspect elements', exact: true }).click()
    const frame = () => page.frames().find((f: { url(): string }) => f.url().startsWith('http://localhost:330'))
    await frame()!.evaluate(() => parent.postMessage({
      type: 'ncfb:element-selected', selector: 'button', text: 'Selected text', componentChain: 'Fixture',
      loc: 'src/App.tsx:1:1', textKind: 'children', locIsAncestor: false, placeholder: '',
      rect: { top: 30, left: 30, width: 100, height: 30 },
    }, '*'))
    const popoverInput = page.getByPlaceholder(/Add a comment|ask Kiro to change it/)
    await popoverInput.fill('Make it larger')
    await popoverInput.press('Enter')
    const chipLabel = 'Fixture > button @ src/App.tsx:1'
    await page.getByText(chipLabel, { exact: true }).waitFor()
    await page.getByRole('button', { name: 'Exit inspector mode', exact: true }).click()

    // Sending joins the chip context ahead of the typed message, then clears both.
    const composer = page.getByPlaceholder('Make the header blue...')
    assert.equal(await composer.inputValue(), 'Make it larger')
    await page.getByTitle('Build', { exact: true }).click()
    await page.getByText('✓ Modified: App.tsx', { exact: true }).waitFor()
    assert.equal(chatBodies.length, 1)
    assert.equal(chatBodies[0].message, '[Element: Fixture > button @ src/App.tsx:1 · text "Selected text"]\nMake it larger')
    assert.equal(chatBodies[0].new_thread, false)
    assert.equal(await page.getByText(chipLabel, { exact: true }).count(), 0)
    assert.equal(await composer.inputValue(), '')

    // New thread. It used to be disabled unless the composer already had
    // text (so clicking it to "start over" did nothing), hidden while a
    // screenshot was attached, and its Cmd+Shift+Enter shortcut could never
    // fire (the handler ran only when Shift was NOT held). Now it arms the
    // next message from an empty composer, can be undone, and disarms after
    // that message is sent.
    await page.getByText('Continuing conversation', { exact: true }).waitFor()
    const newThread = page.getByRole('button', { name: 'New thread: clear context', exact: true })
    assert.equal(await newThread.isDisabled(), false, 'usable with an empty composer')
    await newThread.click()
    await page.getByText("Context cleared: Kiro won't see this chat", { exact: true }).waitFor()
    await page.getByRole('button', { name: 'Keep context', exact: true }).click()
    await page.getByText('Continuing conversation', { exact: true }).waitFor()
    await newThread.click()
    await composer.fill('Start over with a blue theme')
    await page.getByTitle('Build', { exact: true }).click()
    await page.waitForFunction(() => document.body.innerText.includes('(new thread, context cleared)'))
    await page.getByText('Continuing conversation', { exact: true }).waitFor()
    assert.equal(chatBodies.length, 2)
    assert.equal(chatBodies[1].new_thread, true)
    // The keyboard shortcut sends in a new thread directly.
    await composer.fill('Another fresh start')
    await composer.press('Meta+Shift+Enter')
    await page.waitForFunction(() => document.body.innerText.includes('Another fresh start (new thread, context cleared)'))
    assert.equal(chatBodies.length, 3)
    assert.equal(chatBodies[2].new_thread, true)
    assert.equal(await composer.inputValue(), '')

    // A Build-mode question that changes no files says so instead of
    // "✓ Modified: …": the backend saved no version for it.
    await composer.fill('Why is the header blue?')
    await page.getByTitle('Build', { exact: true }).click()
    await page.getByText('No changes, nothing saved', { exact: true }).waitFor()
    assert.equal(chatBodies.length, 4)
    assert.equal(await page.getByText('No changes, nothing saved', { exact: true }).count(), 1)

    // Ask mode: read-only question, streamed answer, Make this change flips back.
    await page.getByRole('group', { name: 'Composer mode' }).getByRole('button', { name: 'Ask' }).click()
    const askComposer = page.getByPlaceholder('Ask about this project — nothing will change...')
    await askComposer.fill('What framework is this?')
    await page.getByTitle('Ask (read-only)', { exact: true }).click()
    await page.getByText('It uses React.', { exact: true }).waitFor()
    assert.deepEqual(askBodies, [{ message: 'What framework is this?' }])
    await page.getByRole('button', { name: 'Make this change' }).click()
    assert.equal(await page.getByRole('group', { name: 'Composer mode' }).getByRole('button', { name: 'Build' }).getAttribute('aria-pressed'), 'true')
    assert.equal(await composer.inputValue(), 'Make this change:\n\n> It uses React.\n\n')

    // Tools > Components > Explain: fills the composer with an explain
    // question in Ask mode (read-only), naming the component and its file.
    // It does not fetch mock props: explaining needs no generated data.
    await composer.fill('')
    await page.getByTitle('Pages, components, and data').click()
    await page.getByRole('button', { name: /^Components/ }).click()
    await page.getByRole('button', { name: 'Explain AppBar', exact: true }).click()
    assert.equal(await page.getByRole('group', { name: 'Composer mode' }).getByRole('button', { name: 'Ask' }).getAttribute('aria-pressed'), 'true')
    const explainText = await askComposer.inputValue()
    assert.match(explainText, /^Explain the AppBar component \(src\/components\/AppBar\.tsx\)/)
    // The menu closes so the answer area is visible.
    assert.equal(await page.getByRole('button', { name: 'Explain AppBar', exact: true }).count(), 0)
    assert.deepEqual(mockPropsRequests, [])
    assert.deepEqual(errors, [])
    await page.close()
  })

  await t.test('versions: preview banner, back to current, and non-destructive rewind', async subtest => {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
    page.setDefaultTimeout(10_000)
    subtest.after(async () => {
      if (!page.isClosed()) {
        console.log('Versions fixture errors:', errors, (await page.locator('body').innerText()).slice(0, 4000))
        await page.screenshot({ path: '/tmp/frontend-review-versions-failure.png' })
        await page.close()
      }
    })
    const errors: string[] = []
    page.on('pageerror', (error: Error) => errors.push(error.message))
    await page.addInitScript(() => localStorage.setItem('no-code-frontend-builder-tour-completed', 'true'))
    const version = (v: number, kind: string, current: boolean) => ({
      timestamp: `stamp-${v}`, version: v, kind, message: 'Saved', created_at: '2026-01-01',
      files_modified: [], summary: null, rewind_of: null, is_current: current,
    })
    let history = { versions: [version(1, 'edit', false), version(2, 'edit', true)], current_version: 2 }
    const calls: string[] = []
    const rewindSse = [
      { status: 'version', version: { version: 3, kind: 'rewind' } },
      { status: 'restarting' },
      { status: 'complete' },
    ].map(event => `data: ${JSON.stringify(event)}\n\n`).join('')
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const method = route.request().method()
      const json = (body: unknown) => route.fulfill({ json: body, headers: cors })
      if (method === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path === '/api/projects/alpha/history/stamp-1/preview') {
        calls.push(`${method} preview`)
        if (method === 'POST') await json({ url: 'http://localhost:3301/snapshot' })
        else await json({ status: 'stopped' })
      } else if (path === '/api/projects/alpha/history/stamp-1/restore') {
        calls.push('POST restore')
        history = { versions: [version(1, 'edit', false), version(2, 'edit', false), version(3, 'rewind', true)], current_version: 3 }
        await route.fulfill({ body: rewindSse, contentType: 'text/event-stream', headers: cors })
      } else if (path === '/api/projects') await json([{ id: 'alpha', name: 'alpha' }])
      else if (path.endsWith('/settings')) await json({ settings: DEFAULT_SETTINGS, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path.endsWith('/auth-status')) await json({ installed: true, logged_in: true })
      else if (path.endsWith('/start')) await json({ url: 'http://localhost:3300/alpha' })
      else if (path.endsWith('/history')) await json(history)
      else await json({ agents: [], starters: [], design_systems: [], routes: [], references: [], manualCount: 0 })
    })
    await page.route('http://localhost:330*/**', (route: Route) => route.fulfill({
      contentType: 'text/html',
      body: '<!doctype html><html><body><h1>Preview fixture</h1></body></html>',
    }))
    await page.goto(url)
    await page.getByRole('button', { name: 'I Understand and Accept' }).click()
    if (await page.getByRole('button', { name: 'alpha', exact: true }).count() === 0) {
      await page.getByRole('button', { name: /^Projects/ }).click()
    }
    await page.getByRole('button', { name: 'alpha', exact: true }).click()
    await page.locator('iframe[title="Preview"]').waitFor()

    // Versions is a real tab: reachable from Review, idempotent on re-click,
    // and Chat replaces it. It used to be a boolean rendered inside the Chat
    // branch, so from Review the click did nothing and a second click went
    // back to Chat.
    const versionsTab = page.getByTitle('Preview, compare, or rewind to an earlier version')
    const versionList = page.getByTitle('Preview v1 without changing the project')
    await page.getByRole('button', { name: /^Review/ }).click()
    await versionsTab.click()
    await versionList.waitFor()
    await versionsTab.click()
    await page.waitForTimeout(100)
    assert.equal(await versionList.count(), 1, 'clicking the active Versions tab is a no-op')
    assert.equal(await versionsTab.getAttribute('aria-pressed'), 'true')
    await page.getByRole('button', { name: 'Chat', exact: true }).click()
    await page.getByPlaceholder(/Make the header blue/).waitFor()
    assert.equal(await versionList.count(), 0)

    // Preview an old version: read-only banner over the snapshot server.
    await versionsTab.click()
    await page.getByTitle('Preview v1 without changing the project').click()
    await page.waitForFunction(() => document.querySelector<HTMLIFrameElement>('iframe[title="Preview"]')?.src.includes(':3301'))
    await page.getByText('Previewing', { exact: false }).waitFor()
    assert.deepEqual(calls, ['POST preview'])

    // Back to current stops the snapshot server and restores the live preview.
    await page.getByRole('button', { name: 'Back to current', exact: true }).click()
    await page.waitForFunction(() => document.querySelector<HTMLIFrameElement>('iframe[title="Preview"]')?.src.includes('/alpha'))
    assert.equal(await page.getByText('Previewing', { exact: false }).count(), 0)
    assert.deepEqual(calls, ['POST preview', 'DELETE preview'])

    // Rewind from the banner: stops the preview first, then streams the
    // non-destructive restore (v1's content becomes new current v3).
    await page.getByTitle('Preview v1 without changing the project').click()
    await page.getByText('Previewing', { exact: false }).waitFor()
    await page.locator('button:has-text("Rewind to v1")').click()
    await page.getByText('✓ v3 · Rewind to v1', { exact: true }).waitFor()
    assert.deepEqual(calls, ['POST preview', 'DELETE preview', 'POST preview', 'DELETE preview', 'POST restore'])
    assert.equal(await page.getByText('Previewing', { exact: false }).count(), 0)
    // The refetched history shows the rewind as the new current version.
    await page.getByText('v3', { exact: true }).first().waitFor()
    assert.deepEqual(errors, [])
    await page.close()
  })

  await t.test('versions: a list opened while a chat change runs marks the new version current when it is saved', async subtest => {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
    page.setDefaultTimeout(10_000)
    subtest.after(async () => {
      if (!page.isClosed()) {
        console.log('Versions-during-edit fixture errors:', errors, (await page.locator('body').innerText()).slice(0, 4000))
        await page.screenshot({ path: '/tmp/frontend-review-versions-during-edit-failure.png' })
        await page.close()
      }
    })
    const errors: string[] = []
    page.on('pageerror', (error: Error) => errors.push(error.message))
    await page.addInitScript(() => localStorage.setItem('no-code-frontend-builder-tour-completed', 'true'))
    const version = (v: number, kind: string, current: boolean) => ({
      timestamp: `stamp-${v}`, version: v, kind, message: kind === 'build' ? 'Initial build' : 'Make it blue',
      created_at: '2026-01-01', files_modified: [], summary: null, rewind_of: null, is_current: current,
    })
    let history = { versions: [version(0, 'build', true)], current_version: 0 }
    let historyFails = false
    let release!: () => void
    const released = new Promise<void>(resolve => { release = resolve })
    let chatReceived!: () => void
    const chatStarted = new Promise<void>(resolve => { chatReceived = resolve })
    const chatSse = [
      { type: 'file_write', file: 'src/App.tsx' },
      { status: 'version', version: { version: 1, kind: 'edit' } },
      { status: 'restarting' },
      { status: 'complete', changed: true },
    ].map(event => `data: ${JSON.stringify(event)}\n\n`).join('')
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown) => route.fulfill({ json: body, headers: cors })
      if (route.request().method() === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path === '/api/projects/alpha/chat') {
        // Held until the test releases it, as a Kiro run would be.
        chatReceived()
        await released
        await route.fulfill({ body: chatSse, contentType: 'text/event-stream', headers: cors })
      } else if (path === '/api/projects') await json([{ id: 'alpha', name: 'alpha' }])
      else if (path.endsWith('/settings')) await json({ settings: DEFAULT_SETTINGS, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path.endsWith('/auth-status')) await json({ installed: true, logged_in: true })
      else if (path.endsWith('/start')) await json({ url: 'http://localhost:3300/alpha' })
      else if (path.endsWith('/history')) {
        if (historyFails) await route.fulfill({ status: 500, json: { error: 'History unavailable' }, headers: cors })
        else await json(history)
      } else await json({ agents: [], starters: [], design_systems: [], routes: [], references: [], manualCount: 0 })
    })
    await page.route('http://localhost:330*/**', (route: Route) => route.fulfill({
      contentType: 'text/html',
      body: '<!doctype html><html><body><h1>Preview fixture</h1></body></html>',
    }))
    await page.goto(url)
    await page.getByRole('button', { name: 'I Understand and Accept' }).click()
    if (await page.getByRole('button', { name: 'alpha', exact: true }).count() === 0) {
      await page.getByRole('button', { name: /^Projects/ }).click()
    }
    await page.getByRole('button', { name: 'alpha', exact: true }).click()
    await page.locator('iframe[title="Preview"]').waitFor()

    // A version row, found by its number; "Current" is the badge inside it.
    const row = (v: number) => page.locator('div.group').filter({ has: page.getByText(`v${v}`, { exact: true }) })
    const currentBadge = (v: number) => row(v).getByText('Current', { exact: true })

    // Submit from Chat, then open Versions while the change is still running:
    // the tab's own fetch lists v0 as current, because v1 does not exist yet.
    await page.getByPlaceholder('Make the header blue...').fill('Make it blue')
    await page.getByTitle('Build', { exact: true }).click()
    await chatStarted
    await page.getByTitle('Preview, compare, or rewind to an earlier version').click()
    await currentBadge(0).waitFor()
    assert.equal(await row(1).count(), 0)

    // v1 is saved. Without switching tabs, the v1 row is marked current and
    // the v0 row is not. Before, the list kept v0 as current until the tab
    // was opened again, because the refresh depended on whether Versions was
    // open when the message was sent.
    history = { versions: [version(0, 'build', false), version(1, 'edit', true)], current_version: 1 }
    release()
    await currentBadge(1).waitFor()
    assert.equal(await currentBadge(0).count(), 0)
    assert.equal(await row(0).count(), 1)
    assert.equal(await page.getByTitle('Preview, compare, or rewind to an earlier version').getAttribute('aria-pressed'), 'true')

    // Saves now refresh the list every time, so a refresh that fails keeps
    // the list already shown for this project instead of emptying it.
    historyFails = true
    await page.getByRole('button', { name: 'Chat', exact: true }).click()
    const failed = page.waitForResponse((r: { url(): string, status(): number }) =>
      r.url().endsWith('/api/projects/alpha/history') && r.status() === 500)
    await page.getByTitle('Preview, compare, or rewind to an earlier version').click()
    await failed
    await page.waitForTimeout(200)
    await currentBadge(1).waitFor()
    assert.equal(await row(0).count(), 1)
    assert.deepEqual(errors, [])
    await page.close()
  })

  await t.test('versions: saving demo data refreshes the version list while Versions is closed', async subtest => {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
    page.setDefaultTimeout(10_000)
    subtest.after(async () => {
      if (!page.isClosed()) {
        console.log('Demo-data save fixture errors:', errors, (await page.locator('body').innerText()).slice(0, 4000))
        await page.screenshot({ path: '/tmp/frontend-review-demo-data-history-failure.png' })
        await page.close()
      }
    })
    const errors: string[] = []
    page.on('pageerror', (error: Error) => errors.push(error.message))
    await page.addInitScript(() => localStorage.setItem('no-code-frontend-builder-tour-completed', 'true'))
    let historyGets = 0
    const writes: unknown[] = []
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const method = route.request().method()
      const json = (body: unknown) => route.fulfill({ json: body, headers: cors })
      if (method === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path === '/api/projects') await json([{ id: 'alpha', name: 'alpha' }])
      else if (path.endsWith('/settings')) await json({ settings: DEFAULT_SETTINGS, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path.endsWith('/auth-status')) await json({ installed: true, logged_in: true })
      else if (path.endsWith('/start')) await json({ url: 'http://localhost:3300/alpha' })
      else if (path.endsWith('/history')) { historyGets++; await json({ versions: [], current_version: writes.length }) }
      else if (path === '/api/projects/alpha/mock-data') {
        await json({ files: [{ path: 'sample.json', size: 20, rows: null, shape: 'object', editable: true }], max_bytes: 2097152, max_rows: 5000 })
      } else if (path === '/api/projects/alpha/mock-data/sample.json' && method === 'PUT') {
        writes.push(route.request().postDataJSON().data)
        await json({ version: { version: 1, kind: 'data' } })
      } else if (path === '/api/projects/alpha/mock-data/sample.json') await json({ file: 'sample.json', data: { text: 'hello' }, shape: 'object' })
      else await json({ agents: [], starters: [], design_systems: [], routes: [], references: [], manualCount: 0 })
    })
    await page.route('http://localhost:330*/**', (route: Route) => route.fulfill({
      contentType: 'text/html',
      body: '<!doctype html><html><body><h1>Preview fixture</h1></body></html>',
    }))
    await page.goto(url)
    await page.getByRole('button', { name: 'I Understand and Accept' }).click()
    if (await page.getByRole('button', { name: 'alpha', exact: true }).count() === 0) {
      await page.getByRole('button', { name: /^Projects/ }).click()
    }
    await page.getByRole('button', { name: 'alpha', exact: true }).click()
    await page.locator('iframe[title="Preview"]').waitFor()
    const versionsTab = page.getByTitle('Preview, compare, or rewind to an earlier version')
    assert.equal(await versionsTab.getAttribute('aria-pressed'), 'false')

    await page.getByTitle('Pages, components, and data').click()
    await page.getByRole('button', { name: /^Data\b/ }).click()
    await page.getByText('sample.json', { exact: true }).click()
    const input = page.locator('input:not([type=file])').first()
    await input.waitFor()
    await input.fill('changed')
    const before = historyGets
    await page.getByRole('button', { name: 'Save', exact: true }).click()
    await page.getByText('✓ v1 · Saved demo data', { exact: true }).waitFor()
    // Before, the list was refreshed only if Versions was open.
    const deadline = Date.now() + 5000
    while (historyGets === before && Date.now() < deadline) await page.waitForTimeout(50)
    assert.ok(historyGets > before, 'the save refreshed the version list')
    assert.deepEqual(writes, [{ text: 'changed' }])
    assert.equal(await versionsTab.getAttribute('aria-pressed'), 'false')
    assert.deepEqual(errors, [])
    await page.close()
  })

  await t.test('preview bridge: load-time subscriptions, theme override, route-driven rescan, runtime errors', async subtest => {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
    page.setDefaultTimeout(10_000)
    subtest.after(async () => {
      if (!page.isClosed()) {
        console.log('Bridge fixture errors:', errors, (await page.locator('body').innerText()).slice(0, 4000))
        await page.screenshot({ path: '/tmp/frontend-review-bridge-failure.png' })
        await page.close()
      }
    })
    const errors: string[] = []
    page.on('pageerror', (error: Error) => errors.push(error.message))
    await page.addInitScript(() => localStorage.setItem('no-code-frontend-builder-tour-completed', 'true'))
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown) => route.fulfill({ json: body, headers: cors })
      if (route.request().method() === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path === '/api/projects') await json([{ id: 'alpha', name: 'alpha' }])
      else if (path.endsWith('/settings')) await json({ settings: DEFAULT_SETTINGS, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path.endsWith('/auth-status')) await json({ installed: true, logged_in: true })
      else if (path.endsWith('/start')) await json({ url: 'http://localhost:3300/alpha' })
      else if (path.endsWith('/history')) await json({ versions: [], current_version: null })
      else await json({ agents: [], starters: [], design_systems: [], routes: [], references: [], manualCount: 0 })
    })
    // The fixture records every message the builder posts into the preview.
    await page.route('http://localhost:330*/**', (route: Route) => route.fulfill({
      contentType: 'text/html',
      body: '<!doctype html><html><body><script>window.msgs=[];window.addEventListener("message",e=>{try{window.msgs.push(JSON.stringify(e.data))}catch{}})</script><h1>Preview fixture</h1></body></html>',
    }))
    await page.goto(url)
    await page.getByRole('button', { name: 'I Understand and Accept' }).click()
    if (await page.getByRole('button', { name: 'alpha', exact: true }).count() === 0) {
      await page.getByRole('button', { name: /^Projects/ }).click()
    }
    await page.getByRole('button', { name: 'alpha', exact: true }).click()
    await page.locator('iframe[title="Preview"]').waitFor()
    const frame = () => page.frames().find((f: { url(): string }) => f.url().startsWith('http://localhost:330'))!
    const posted = (): Promise<{ type: string; mode?: string }[]> => frame().evaluate(() => (window as unknown as { msgs: string[] }).msgs.map(m => JSON.parse(m) as { type: string; mode?: string }))
    const postedTypes = async () => (await posted()).map(m => m.type)
    const send = (payload: unknown) => frame().evaluate((data: unknown) => parent.postMessage(data, '*'), payload)

    // On load the builder subscribes to errors and route reports, then asks
    // for the first a11y scan (~1.5s later).
    await frame().waitForFunction(() =>
      (window as unknown as { msgs: string[] }).msgs.some(m => m.includes('ncfb:errors-subscribe'))
      && (window as unknown as { msgs: string[] }).msgs.some(m => m.includes('ncfb:subscribe-routes')))
    await frame().waitForFunction(() => (window as unknown as { msgs: string[] }).msgs.some(m => m.includes('ncfb:run-a11y')))

    // Theme override posts ncfb:set-theme into the preview; an honest
    // "nothing changed" reply surfaces the missing-scheme notice.
    await page.locator('[data-tour="theme-override"]').click()
    await frame().waitForFunction(() => (window as unknown as { msgs: string[] }).msgs.some(m => m.includes('ncfb:set-theme')))
    const themeMsg = (await posted()).find((m: { type: string }) => m.type === 'ncfb:set-theme')
    assert.equal(themeMsg?.mode, 'dark')
    await send({ type: 'ncfb:theme-applied', mode: 'dark', changed: false })
    await page.getByText('This prototype has no dark-mode styles yet', { exact: true }).waitFor()

    // A client-side route change re-runs the a11y scan after a short debounce.
    const runsBefore = (await postedTypes()).filter((t: string) => t === 'ncfb:run-a11y').length
    await send({ type: 'ncfb:route-changed', path: '/about' })
    await frame().waitForFunction((before: number) =>
      (window as unknown as { msgs: string[] }).msgs.filter(m => m.includes('ncfb:run-a11y')).length > before, runsBefore)
    await send({ type: 'ncfb:a11y-results', path: '/about', score: 88, violations: [] })
    await page.getByText('A11y: 88', { exact: true }).waitFor()

    // A colour-scheme change re-scans too (contrast is theme-dependent), and
    // two rapid changes — the app's own toggle followed by the override —
    // collapse into one scan. Before this the badge kept the stale score
    // until the user clicked it.
    const runsBeforeTheme = (await postedTypes()).filter((t: string) => t === 'ncfb:run-a11y').length
    await send({ type: 'ncfb:theme-changed', dark: true })
    await send({ type: 'ncfb:theme-changed', dark: false })
    await frame().waitForFunction((before: number) =>
      (window as unknown as { msgs: string[] }).msgs.filter(m => m.includes('ncfb:run-a11y')).length > before, runsBeforeTheme)
    await page.waitForTimeout(900)
    assert.equal((await postedTypes()).filter((t: string) => t === 'ncfb:run-a11y').length, runsBeforeTheme + 1, 'debounced to one scan')
    await send({ type: 'ncfb:a11y-results', path: '/about', score: 79, violations: [] })
    await page.getByText('A11y: 79', { exact: true }).waitFor()

    // Runtime errors from the preview land in the errors badge and panel.
    await send({ type: 'ncfb:runtime-error', kind: 'error', message: 'boom', stack: '', source: 'src/App.tsx', line: 3, col: 1, time: Date.now() })
    await page.getByTitle('Runtime errors in the preview').click()
    await page.getByText('Runtime errors (1)', { exact: true }).waitFor()
    await page.getByText('boom', { exact: true }).waitFor()
    assert.deepEqual(errors, [])
    await page.close()
  })

  await t.test('inspector: Edit text posts ncfb:edit-text and the applied edit cuts a version', async subtest => {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
    page.setDefaultTimeout(10_000)
    subtest.after(async () => {
      if (!page.isClosed()) {
        console.log('Inspector fixture errors:', errors, (await page.locator('body').innerText()).slice(0, 4000))
        await page.screenshot({ path: '/tmp/frontend-review-inspector-failure.png' })
        await page.close()
      }
    })
    const errors: string[] = []
    page.on('pageerror', (error: Error) => errors.push(error.message))
    await page.addInitScript(() => localStorage.setItem('no-code-frontend-builder-tour-completed', 'true'))
    const textEdits: { loc: string; kind: string; old: string; new: string }[] = []
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown) => route.fulfill({ json: body, headers: cors })
      if (route.request().method() === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path === '/api/projects/alpha/source/text') {
        textEdits.push(route.request().postDataJSON() as never)
        await json({ status: 'ok', version: { version: 4, kind: 'edit' } })
      } else if (path === '/api/projects') await json([{ id: 'alpha', name: 'alpha' }])
      else if (path.endsWith('/settings')) await json({ settings: DEFAULT_SETTINGS, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path.endsWith('/auth-status')) await json({ installed: true, logged_in: true })
      else if (path.endsWith('/start')) await json({ url: 'http://localhost:3300/alpha' })
      else if (path.endsWith('/history')) await json({ versions: [], current_version: null })
      else await json({ agents: [], starters: [], design_systems: [], routes: [], references: [], manualCount: 0 })
    })
    await page.route('http://localhost:330*/**', (route: Route) => route.fulfill({
      contentType: 'text/html',
      body: '<!doctype html><html><body><script>window.msgs=[];window.addEventListener("message",e=>{try{window.msgs.push(JSON.stringify(e.data))}catch{}})</script><button>Selected text</button></body></html>',
    }))
    await page.goto(url)
    await page.getByRole('button', { name: 'I Understand and Accept' }).click()
    if (await page.getByRole('button', { name: 'alpha', exact: true }).count() === 0) {
      await page.getByRole('button', { name: /^Projects/ }).click()
    }
    await page.getByRole('button', { name: 'alpha', exact: true }).click()
    await page.locator('iframe[title="Preview"]').waitFor()
    const frame = () => page.frames().find((f: { url(): string }) => f.url().startsWith('http://localhost:330'))!
    const send = (payload: unknown) => frame().evaluate((data: unknown) => parent.postMessage(data, '*'), payload)

    await page.getByRole('button', { name: 'Inspect elements', exact: true }).click()
    await send({
      type: 'ncfb:element-selected', selector: 'button', text: 'Selected text', componentChain: 'Fixture',
      loc: 'src/App.tsx:1:1', textKind: 'children', locIsAncestor: false, placeholder: '',
      rect: { top: 30, left: 30, width: 100, height: 30 },
    })
    // "Edit text" starts a deterministic in-place edit: the builder posts
    // ncfb:edit-text with the element's source location into the preview.
    await page.getByRole('button', { name: 'Edit text', exact: true }).click()
    await frame().waitForFunction(() =>
      (window as unknown as { msgs: string[] }).msgs.some(m => m.includes('ncfb:edit-text') && m.includes('src/App.tsx:1:1')))
    // The request carries a per-edit nonce the plugin must echo back; a reply
    // without it (or with a different loc) is dropped.
    const nonce = await frame().evaluate(() => {
      const msgs = (window as unknown as { msgs: string[] }).msgs.map(m => JSON.parse(m) as { type: string; nonce?: string })
      return msgs.find(m => m.type === 'ncfb:edit-text')!.nonce
    })
    assert.match(nonce!, /^[0-9a-f]{32}$/)
    await send({ type: 'ncfb:text-edited', loc: 'src/App.tsx:1:1', old: 'Selected text', new: 'Forged' })
    await send({ type: 'ncfb:text-edited', loc: 'src/Other.tsx:9:9', old: 'Selected text', new: 'Forged', nonce })
    await page.waitForTimeout(100)
    assert.deepEqual(textEdits, [], 'uncorrelated replies must not reach the backend')
    // The preview reports the finished edit with the nonce; the builder saves
    // it (no Kiro) and logs the coalesced version.
    await send({ type: 'ncfb:text-edited', loc: 'src/App.tsx:1:1', old: 'Selected text', new: 'Renamed text', nonce })
    await page.getByText('✓ v4 · Edited text in src/App.tsx', { exact: true }).waitFor()
    assert.deepEqual(textEdits, [{ loc: 'src/App.tsx:1:1', kind: 'children', old: 'Selected text', new: 'Renamed text' }])
    // Replaying the consumed nonce is dropped too.
    await send({ type: 'ncfb:text-edited', loc: 'src/App.tsx:1:1', old: 'Renamed text', new: 'Replayed', nonce })
    await page.waitForTimeout(100)
    assert.equal(textEdits.length, 1)
    assert.deepEqual(errors, [])
    await page.close()
  })

  await t.test('import wizard: analyze errors, config card, copy mode, and import-and-open', async subtest => {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
    page.setDefaultTimeout(10_000)
    subtest.after(async () => {
      if (!page.isClosed()) {
        console.log('Import fixture errors:', errors, (await page.locator('body').innerText()).slice(0, 4000))
        await page.screenshot({ path: '/tmp/frontend-review-import-failure.png' })
        await page.close()
      }
    })
    const errors: string[] = []
    page.on('pageerror', (error: Error) => errors.push(error.message))
    await page.addInitScript(() => localStorage.setItem('no-code-frontend-builder-tour-completed', 'true'))
    const config = {
      name: 'demo-app', type: 'node', framework: 'react', language: 'ts',
      dev_command: 'npm run dev', dev_cwd: '.', port_arg: null, default_port: 5173,
      main_files: ['src/App.tsx'], install_commands: [], description: 'A demo app', notes: null,
    }
    let analysis: 'http-error' | 'stream-error' | 'success' = 'http-error'
    const imports: { path: string; name: string; copy: boolean }[] = []
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown) => route.fulfill({ json: body, headers: cors })
      if (route.request().method() === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path === '/api/projects/analyze') {
        if (analysis === 'http-error') {
          await route.fulfill({ status: 400, json: { error: 'HTML-only projects are not supported.' }, headers: cors })
          return
        }
        const event = analysis === 'stream-error' ? { error: 'No package.json found in that folder' } : { status: 'complete', config }
        await route.fulfill({ body: `data: ${JSON.stringify(event)}\n\n`, contentType: 'text/event-stream', headers: cors })
      } else if (path === '/api/projects/import') {
        imports.push(route.request().postDataJSON() as never)
        await json({ project_id: 'imported-1' })
      } else if (path === '/api/projects') await json([{ id: 'imported-1', name: 'imported-1' }])
      else if (path.endsWith('/settings')) await json({ settings: DEFAULT_SETTINGS, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path.endsWith('/auth-status')) await json({ installed: true, logged_in: true })
      else if (path.endsWith('/start')) await json({ url: 'http://localhost:3300/imported-1' })
      else if (path.endsWith('/history')) await json({ versions: [], current_version: null })
      else await json({ agents: [], starters: [], design_systems: [], routes: [], references: [], manualCount: 0 })
    })
    await page.route('http://localhost:330*/**', (route: Route) => route.fulfill({
      contentType: 'text/html',
      body: '<!doctype html><html><body><h1>Imported fixture</h1></body></html>',
    }))
    await page.goto(url)
    await page.getByRole('button', { name: 'I Understand and Accept' }).click()
    await page.getByRole('button', { name: /^Projects/ }).click()
    // The Import button's hover hint states the prerequisites up front: on the
    // desktop app the folder picker opens before the dialog does.
    await page.getByRole('button', { name: 'Import Existing Project' }).hover()
    await page.getByRole('tooltip').getByText(/package\.json and a dev or start script/).waitFor()
    await page.getByRole('button', { name: 'Import Existing Project' }).click()
    await page.getByRole('heading', { name: 'Import Existing Project' }).waitFor()

    // The dialog lists them in full before anything is analyzed.
    const prereqs = page.getByTestId('import-prereqs')
    await prereqs.getByText('Before you import').waitFor()
    for (const text of [/^Import only projects you trust\. Analysis sends project content to Kiro, and installs, previews and Kiro's commands run with your user account's access\.$/,
      /HTML-only folders are not supported/, /npm, pnpm, yarn or bun script/,
      /work only in projects created here/, /Copy leaves the original untouched/]) {
      assert.equal(await prereqs.getByText(text).count(), 1, String(text))
    }

    // Analyze failure surfaces the backend error inline.
    const pathInput = page.getByPlaceholder('/path/to/your/project')
    await pathInput.fill('/tmp/demo-app')
    await page.getByRole('button', { name: 'Analyze', exact: true }).click()
    await page.getByText('HTML-only projects are not supported.', { exact: true }).waitFor()
    assert.equal(imports.length, 0)
    analysis = 'stream-error'
    await page.getByRole('button', { name: 'Analyze', exact: true }).click()
    await page.getByText('No package.json found in that folder', { exact: true }).waitFor()

    // A successful analysis renders the config card; copy mode is honored.
    analysis = 'success'
    await page.getByRole('button', { name: 'Analyze', exact: true }).click()
    await page.getByText('demo-app', { exact: true }).waitFor()
    await page.getByText('node • react • ts', { exact: true }).waitFor()
    await page.getByText('Copy project files (instead of linking to the original)').click()
    await page.getByRole('button', { name: 'Import & Open Project' }).click()
    await page.locator('iframe[title="Preview"]').waitFor()
    await page.waitForFunction(() => document.querySelector<HTMLIFrameElement>('iframe[title="Preview"]')?.src.includes('/imported-1'))
    assert.equal(imports.length, 1)
    assert.equal(imports[0].path, '/tmp/demo-app')
    assert.equal(imports[0].name, 'demo-app')
    assert.equal(imports[0].copy, true)
    assert.equal(await page.getByRole('heading', { name: 'Import Existing Project' }).count(), 0)
    assert.deepEqual(errors, [])
    await page.close()
  })

  await t.test('a11y: score badge, panel, re-scan request, and Fix with Kiro prefill', async subtest => {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
    page.setDefaultTimeout(10_000)
    subtest.after(async () => {
      if (!page.isClosed()) {
        console.log('A11y fixture errors:', errors, (await page.locator('body').innerText()).slice(0, 4000))
        await page.screenshot({ path: '/tmp/frontend-review-a11y-failure.png' })
        await page.close()
      }
    })
    const errors: string[] = []
    page.on('pageerror', (error: Error) => errors.push(error.message))
    await page.addInitScript(() => localStorage.setItem('no-code-frontend-builder-tour-completed', 'true'))
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown) => route.fulfill({ json: body, headers: cors })
      if (route.request().method() === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path === '/api/projects') await json([{ id: 'alpha', name: 'alpha' }])
      else if (path.endsWith('/settings')) await json({ settings: DEFAULT_SETTINGS, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path.endsWith('/auth-status')) await json({ installed: true, logged_in: true })
      else if (path.endsWith('/start')) await json({ url: 'http://localhost:3300/alpha' })
      else if (path.endsWith('/history')) await json({ versions: [], current_version: null })
      else await json({ agents: [], starters: [], design_systems: [], routes: [], references: [], manualCount: 0 })
    })
    await page.route('http://localhost:330*/**', (route: Route) => route.fulfill({
      contentType: 'text/html',
      body: '<!doctype html><html><body><script>window.msgs=[];window.addEventListener("message",e=>{try{window.msgs.push(JSON.stringify(e.data))}catch{}})</script><h1>Preview fixture</h1></body></html>',
    }))
    await page.goto(url)
    await page.getByRole('button', { name: 'I Understand and Accept' }).click()
    if (await page.getByRole('button', { name: 'alpha', exact: true }).count() === 0) {
      await page.getByRole('button', { name: /^Projects/ }).click()
    }
    await page.getByRole('button', { name: 'alpha', exact: true }).click()
    await page.locator('iframe[title="Preview"]').waitFor()
    const frame = () => page.frames().find((f: { url(): string }) => f.url().startsWith('http://localhost:330'))!
    const send = (payload: unknown) => frame().evaluate((data: unknown) => parent.postMessage(data, '*'), payload)
    const a11yRuns = () => frame().evaluate(() =>
      (window as unknown as { msgs: string[] }).msgs.filter(m => m.includes('ncfb:run-a11y')).length)

    await send({
      type: 'ncfb:a11y-results', path: '/', score: 62,
      violations: [{ id: 'color-contrast', impact: 'serious', description: 'contrast', help: 'Elements must have sufficient color contrast', nodes: 3, targets: ['.btn'] }],
    })
    await page.getByText('A11y: 62', { exact: true }).waitFor()

    // Opening the panel triggers a fresh scan request into the preview.
    const before = await a11yRuns()
    await page.getByTitle('Accessibility score (click to scan)').click()
    await page.getByText('62/100', { exact: true }).waitFor()
    await page.getByText('Elements must have sufficient color contrast', { exact: false }).first().waitFor()
    await frame().waitForFunction((count: number) =>
      (window as unknown as { msgs: string[] }).msgs.filter(m => m.includes('ncfb:run-a11y')).length > count, before)

    // Fix with Kiro prefills the composer with the violation list and closes the panel.
    await page.getByRole('button', { name: 'Fix with Kiro', exact: true }).click()
    const composer = page.getByPlaceholder('Make the header blue...')
    assert.equal(await composer.inputValue(),
      'Fix these accessibility issues on / reported by axe-core, keeping the current design:\n'
      + '- color-contrast (serious, 3 elements): Elements must have sufficient color contrast — e.g. .btn')
    assert.equal(await page.getByText('62/100', { exact: true }).count(), 0)
    assert.deepEqual(errors, [])
    await page.close()
  })

  await t.test('dialogs: focus moves in, Tab stays inside, Escape closes, focus returns to the trigger', async subtest => {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
    page.setDefaultTimeout(10_000)
    subtest.after(async () => {
      if (!page.isClosed()) {
        console.log('Dialog fixture errors:', errors, (await page.locator('body').innerText()).slice(0, 4000))
        await page.screenshot({ path: '/tmp/frontend-review-dialog-failure.png' })
        await page.close()
      }
    })
    const errors: string[] = []
    page.on('pageerror', (error: Error) => errors.push(error.message))
    await page.addInitScript(() => localStorage.setItem('no-code-frontend-builder-tour-completed', 'true'))
    const version = (v: number, current: boolean) => ({
      timestamp: `stamp-${v}`, version: v, kind: 'edit', message: 'Saved', created_at: '2026-01-01',
      files_modified: [], summary: null, rewind_of: null, is_current: current,
    })
    const diff = {
      timestamp: 'stamp-1', version: 1, file_count: 1,
      diffs: [{ file: 'src/App.tsx', status: 'modified', collapsed: false, diff: '@@ -1 +1 @@\n-old line\n+new line' }],
    }
    let diffRequests = 0
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown) => route.fulfill({ json: body, headers: cors })
      if (route.request().method() === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path === '/api/projects/alpha/history/stamp-1/diff') {
        diffRequests += 1
        await json(diff)
      } else if (path === '/api/projects') await json([{ id: 'alpha', name: 'alpha' }])
      else if (path.endsWith('/settings')) await json({ settings: DEFAULT_SETTINGS, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path.endsWith('/auth-status')) await json({ installed: true, logged_in: true })
      else if (path.endsWith('/start')) await json({ url: 'http://localhost:3300/alpha' })
      else if (path.endsWith('/history')) await json({ versions: [version(1, false), version(2, true)], current_version: 2 })
      else await json({ agents: [], starters: [], design_systems: [], routes: [], references: [], manualCount: 0 })
    })
    await page.route('http://localhost:330*/**', (route: Route) => route.fulfill({
      contentType: 'text/html',
      body: '<!doctype html><html><body><h1>Preview fixture</h1></body></html>',
    }))
    // Where keyboard focus is, described from outside the dialog: the accessible
    // name of the dialog that contains it, or the trigger's title, or the tag.
    const describeFocus = () => {
      const el = document.activeElement as HTMLElement | null
      const dialog = el?.closest('[role="dialog"]')
      if (dialog) return `dialog:${dialog.getAttribute('aria-labelledby') ? document.getElementById(dialog.getAttribute('aria-labelledby')!)?.textContent : ''}`
      return el?.getAttribute('title') || el?.tagName.toLowerCase() || 'none'
    }
    const focusLocation = () => page.evaluate(describeFocus)
    // Focus restore runs a tick after the dialog unmounts, so poll for it.
    const waitForFocus = async (expected: string) => {
      try {
        await page.waitForFunction(([fn, want]: [string, string]) => new Function(`return (${fn})()`)() === want,
          [describeFocus.toString(), expected] as [string, string], { timeout: 3000 })
      } catch {
        assert.equal(await focusLocation(), expected)
      }
    }
    await page.goto(url)
    await page.getByRole('button', { name: 'I Understand and Accept' }).click()

    // Diff viewer (builder): opened from the version list, dismissable by Escape
    // and, as before, by clicking the backdrop.
    if (await page.getByRole('button', { name: 'alpha', exact: true }).count() === 0) {
      await page.getByRole('button', { name: /^Projects/ }).click()
    }
    await page.getByRole('button', { name: 'alpha', exact: true }).click()
    await page.locator('iframe[title="Preview"]').waitFor()
    await page.getByTitle('Preview, compare, or rewind to an earlier version').click()
    const compare = page.getByTitle('Compare with current')
    await compare.click()
    const diffDialog = page.getByRole('dialog', { name: /^Changes from v1 to current/ })
    await diffDialog.waitFor()
    await page.getByText('+new line', { exact: true }).waitFor()
    assert.equal(diffRequests, 1)
    assert.equal(await focusLocation(), 'dialog:Changes from v1 to current (v2)')
    await page.screenshot({ path: '/tmp/frontend-review-dialog-diff.png' })
    await page.keyboard.press('Escape')
    await diffDialog.waitFor({ state: 'detached' })
    await waitForFocus('Compare with current')

    await compare.click()
    await diffDialog.waitFor()
    await page.locator('[data-slot="dialog-overlay"]').click({ position: { x: 8, y: 8 } })
    await diffDialog.waitFor({ state: 'detached' })
    assert.equal(diffRequests, 2)

    // Regression: the current version's button was disabled. It now shows what the
    // current version changed, by comparing the version just before it (v1) with current.
    const changes = page.getByTitle('Show changes from v1')
    assert.equal(await changes.isEnabled(), true)
    await changes.click()
    await diffDialog.waitFor()
    await page.getByText('+new line', { exact: true }).waitFor()
    assert.equal(diffRequests, 3)
    await page.keyboard.press('Escape')
    await diffDialog.waitFor({ state: 'detached' })
    assert.deepEqual(errors, [])
    await page.close()
  })

  await t.test('design systems dialog: every row fits, so the delete button needs no horizontal scroll', async subtest => {
    // Regression: the dialog's own sm:max-w-lg outranked max-w-2xl, so rows with
    // Use, Edit and Delete were wider than the dialog and the trash icon sat
    // behind a horizontal scrollbar.
    const page = await browser.newPage({ viewport: { width: 1280, height: 800 } })
    page.setDefaultTimeout(10_000)
    subtest.after(async () => {
      if (!page.isClosed()) {
        await page.screenshot({ path: '/tmp/frontend-review-design-systems-failure.png' })
        await page.close()
      }
    })
    const errors: string[] = []
    page.on('pageerror', (error: Error) => errors.push(error.message))
    await page.addInitScript(() => localStorage.setItem('no-code-frontend-builder-tour-completed', 'true'))
    const system = (id: string, name: string) => ({
      id, name, description: '', component_lib: 'cloudscape', theme_mode: 'dark',
      brand_colors: { primary: '#7c3aed', secondary: '#db2777', accent: '#0891b2' }, neutrals: null,
      font: 'geometric', radius: 'full', density: 'comfortable', notes: '', version: 1, created_at: '', updated_at: '',
    })
    const systems = [system('midnight-violet', 'Midnight Violet'), system('service-indigo', 'Service Indigo'),
      system('a-long-one', 'A Design System With A Rather Long Descriptive Name')]
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown) => route.fulfill({ json: body, headers: cors })
      if (route.request().method() === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path === '/api/projects') await json([])
      else if (path.endsWith('/settings')) await json({ settings: DEFAULT_SETTINGS, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path.endsWith('/auth-status')) await json({ installed: true, logged_in: true })
      else await json({ agents: [], starters: [], design_systems: systems, options: {}, routes: [], references: [], models: [], manualCount: 0 })
    })
    await page.goto(url)
    await page.getByRole('button', { name: 'I Understand and Accept' }).click()
    await page.getByTitle('Design system', { exact: true }).click()
    const dialog = page.getByRole('dialog', { name: 'Design Systems' })
    await dialog.waitFor()
    await page.getByRole('button', { name: 'Delete Midnight Violet' }).waitFor()
    const overflow = await dialog.evaluate((el: HTMLElement) => el.scrollWidth - el.clientWidth)
    assert.ok(overflow <= 0, `dialog scrolls horizontally by ${overflow}px`)
    const box = (await dialog.boundingBox())!
    assert.ok(box.width > 640, `dialog is only ${box.width}px wide`)
    for (const s of systems) {
      const trash = (await page.getByRole('button', { name: `Delete ${s.name}` }).boundingBox())!
      assert.ok(trash.x + trash.width <= box.x + box.width, `delete button for ${s.name} is outside the dialog`)
    }
    // A narrow window: the long name truncates rather than adding a scrollbar.
    await page.setViewportSize({ width: 700, height: 800 })
    assert.ok(await dialog.evaluate((el: HTMLElement) => el.scrollWidth <= el.clientWidth), 'dialog scrolls horizontally at 700px')
    assert.deepEqual(errors, [])
    await page.close()
  })

  await t.test('component library: a starter keeps its library over a saved design system, and choosing a system never changes it', async subtest => {
    // Regression: the owner's saved "Roastery" design system was set to
    // Material UI. Loading the Coffee roaster starter (Cloudscape) reused it
    // and silently switched the build to Material UI. Design systems no
    // longer carry a library; the fixtures still send the field an earlier
    // version stored, which the renderer must ignore.
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } })
    page.setDefaultTimeout(10_000)
    subtest.after(async () => {
      if (!page.isClosed()) {
        await page.screenshot({ path: '/tmp/frontend-review-component-library-failure.png' })
        await page.close()
      }
    })
    const errors: string[] = []
    page.on('pageerror', (error: Error) => errors.push(error.message))
    await page.addInitScript(() => localStorage.setItem('no-code-frontend-builder-tour-completed', 'true'))
    const legacy = (id: string, name: string, component_lib: string, theme_mode: string) => ({
      id, name, description: '', component_lib, theme_mode,
      brand_colors: { primary: '#c97b3a', secondary: '#6b3e26', accent: '#e8b86d' }, neutrals: null,
      font: 'system', radius: 'sm', density: 'compact', notes: '', version: 1, created_at: '', updated_at: '',
    })
    const systems = [legacy('roastery', 'Roastery', 'mui', 'dark'), legacy('service-indigo', 'Service Indigo', 'antd', 'light')]
    const starter = {
      id: 'coffee-roaster-ops', title: 'Coffee roaster operations', tagline: 'Inventory, roast batches and wholesale orders',
      component_lib: 'cloudscape', theme_mode: 'dark', thumbnail_svg: null,
    }
    const brief = 'Build an internal operations app for a small coffee roaster. '.repeat(6)
    const creates: unknown[] = []
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const method = route.request().method()
      const json = (body: unknown, status = 200) => route.fulfill({ status, json: body, headers: cors })
      if (method === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path === '/api/projects') await json([])
      else if (path === '/api/settings') await json({ settings: { ...DEFAULT_SETTINGS, component_lib: 'shadcn' }, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path.endsWith('/auth-status')) await json({ installed: true, logged_in: true })
      else if (path === '/api/starters') await json({ starters: [{ ...starter, has_design_system: true }] })
      else if (path === '/api/starters/coffee-roaster-ops') {
        await json({ starter: { ...starter, order: 1, prompt: brief, design_system: {
          name: 'Roastery', description: '', theme_mode: 'dark', brand_colors: systems[0].brand_colors,
          neutrals: null, font: 'system', radius: 'sm', density: 'compact', notes: '' } } })
      } else if (path === '/api/design-systems' && method === 'POST') {
        creates.push(route.request().postDataJSON())
        await json({ error: "Design system 'roastery' already exists" }, 409)
      } else if (path === '/api/design-systems') await json({ design_systems: systems, options: {} })
      else await json({ agents: [], starters: [], design_systems: [], routes: [], references: [], models: [], manualCount: 0 })
    })
    await page.goto(url)
    await page.getByRole('button', { name: 'I Understand and Accept' }).click()
    const library = page.locator('[data-tour="component-lib"] [role="combobox"]')
    const designSystem = page.getByTitle('Design system', { exact: true })
    await page.waitForFunction(() => document.querySelector('[data-tour="component-lib"] [role="combobox"]')?.textContent === 'ShadCN')

    await page.getByTitle(/^Coffee roaster operations/).click()
    await page.getByRole('status').filter({ hasText: 'Starter loaded' }).waitFor()
    assert.equal(creates.length, 1, 'the starter offers its design system once')
    assert.equal(await designSystem.innerText(), 'Roastery')
    assert.equal(await library.innerText(), 'Cloudscape', 'the saved Roastery must not switch the starter to Material UI')

    // Choosing a design system keeps the library the user picked.
    await library.click()
    await page.getByRole('option', { name: 'Material UI' }).click()
    assert.equal(await library.innerText(), 'Material UI')
    await designSystem.click()
    const dialog = page.getByRole('dialog', { name: 'Design Systems' })
    await dialog.waitFor()
    for (const label of ['Material UI', 'Ant Design', 'Cloudscape']) {
      assert.equal(await dialog.getByText(label).count(), 0, `the design system list names ${label}`)
    }
    await dialog.locator('div.rounded-lg.border', { hasText: 'Service Indigo' }).getByRole('button', { name: 'Use' }).click()
    await dialog.waitFor({ state: 'detached' })
    assert.equal(await designSystem.innerText(), 'Service Indigo')
    assert.equal(await library.innerText(), 'Material UI')

    // The editor has no component library picker.
    await designSystem.click()
    await dialog.waitFor()
    await dialog.locator('div.rounded-lg.border', { hasText: 'Roastery' }).getByRole('button', { name: 'Edit' }).click()
    const editor = page.getByRole('dialog', { name: 'Edit Roastery' })
    await editor.getByText('Color mode', { exact: true }).waitFor()
    assert.equal(await editor.getByText('Component library').count(), 0)
    assert.deepEqual(await editor.getByRole('combobox').allInnerTexts(), ['Dark', 'System default', 'Slight', 'Compact'])
    await page.keyboard.press('Escape')
    await editor.waitFor({ state: 'detached' })
    assert.equal(await library.innerText(), 'Material UI')
    assert.deepEqual(errors, [])
    await page.close()
  })

  await t.test('color mode: a starter takes its design system\'s mode, names a saved one that differs, and the build sends the composer\'s mode', async subtest => {
    // Regression: applyStarter set the starter's own theme_mode, then
    // selected a saved design system with the same name, which overwrote it.
    // A saved "Roastery" set to light turned the dark Coffee roaster starter
    // light without saying so. Starters no longer have a color mode; the
    // fixtures still send the top-level field an earlier version had, which
    // the renderer must ignore.
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } })
    page.setDefaultTimeout(10_000)
    subtest.after(async () => {
      if (!page.isClosed()) {
        await page.screenshot({ path: '/tmp/frontend-review-starter-color-mode-failure.png' })
        await page.close()
      }
    })
    const errors: string[] = []
    page.on('pageerror', (error: Error) => errors.push(error.message))
    await page.addInitScript(() => localStorage.setItem('no-code-frontend-builder-tour-completed', 'true'))
    const colors = { primary: '#c97b3a', secondary: '#6b3e26', accent: '#e8b86d' }
    const system = (name: string, theme_mode: string) => ({
      name, description: '', theme_mode, brand_colors: colors, neutrals: null,
      font: 'system', radius: 'sm', density: 'compact', notes: '',
    })
    const saved = (id: string, name: string, theme_mode: string) => ({ id, ...system(name, theme_mode), version: 1, created_at: '', updated_at: '' })
    // The user saved Roastery as light; Night Ops is not saved yet.
    const store = [saved('roastery', 'Roastery', 'light')]
    const brief = 'Build an internal operations app for a small team with tables and forms. '.repeat(5)
    const starters = {
      'shipment-control-tower': { title: 'Shipment control tower', component_lib: 'cloudscape', design_system: system('Night Ops', 'dark') },
      'coffee-roaster-ops': { title: 'Coffee roaster operations', component_lib: 'cloudscape', design_system: system('Roastery', 'dark'), theme_mode: 'dark' },
      'plain-brief': { title: 'Plain brief', component_lib: 'shadcn', design_system: null },
    } as Record<string, { title: string; component_lib: string; design_system: ReturnType<typeof system> | null; theme_mode?: string }>
    const builds: { theme_mode: string; settings: { design_system: string } }[] = []
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const method = route.request().method()
      const json = (body: unknown, status = 200) => route.fulfill({ status, json: body, headers: cors })
      const starterId = path.startsWith('/api/starters/') ? path.slice('/api/starters/'.length) : ''
      if (method === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path === '/api/build/stream') {
        builds.push(route.request().postDataJSON() as never)
        await route.fulfill({ body: `data: ${JSON.stringify({ error: 'fixture stops here' })}\n\n`, contentType: 'text/event-stream', headers: cors })
      } else if (path === '/api/projects') await json([])
      // The app default color mode is light.
      else if (path === '/api/settings') await json({ settings: { ...DEFAULT_SETTINGS, component_lib: 'shadcn', theme_mode: 'light' }, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path.endsWith('/auth-status')) await json({ installed: true, logged_in: true })
      else if (path.endsWith('/history')) await json({ versions: [], current_version: null })
      else if (path === '/api/starters') {
        await json({ starters: Object.entries(starters).map(([id, s]) => ({
          id, title: s.title, tagline: 'Fixture', component_lib: s.component_lib, thumbnail_svg: null,
          theme_mode: s.design_system?.theme_mode ?? null, has_design_system: s.design_system !== null,
        })) })
      } else if (starterId in starters) {
        await json({ starter: { id: starterId, order: 1, tagline: 'Fixture', prompt: brief, thumbnail_svg: null, ...starters[starterId] } })
      } else if (path === '/api/design-systems' && method === 'POST') {
        const body = route.request().postDataJSON() as unknown as ReturnType<typeof system>
        const id = body.name.toLowerCase().replace(/\s+/g, '-')
        if (store.some(d => d.id === id)) await json({ error: `Design system '${id}' already exists` }, 409)
        else {
          const created = saved(id, body.name, body.theme_mode)
          store.push(created)
          await json(created, 201)
        }
      } else if (path === '/api/design-systems') await json({ design_systems: store, options: {} })
      else await json({ agents: [], starters: [], design_systems: [], routes: [], references: [], models: [], manualCount: 0 })
    })
    await page.goto(url)
    await page.getByRole('button', { name: 'I Understand and Accept' }).click()
    const designSystem = page.getByTitle('Design system', { exact: true })
    const notice = page.getByRole('status').filter({ hasText: 'Starter loaded' })
    // The composer's color mode, as the component preview shows it.
    const composerTheme = async () => {
      await page.getByTitle('Preview components').click()
      const src = await page.locator('iframe[title$="component preview"]').getAttribute('src')
      await page.keyboard.press('Escape')
      await page.getByRole('dialog', { name: 'Component Library Preview' }).waitFor({ state: 'detached' })
      return new URL(src!, 'http://x/').searchParams.get('theme')
    }
    const loadStarter = async (title: string) => {
      await page.getByTitle(new RegExp(`^${title}`)).click()
      await notice.waitFor()
      return notice.innerText()
    }
    const build = async (name: string) => {
      await page.getByRole('button', { name: /^Build/ }).click()
      await page.getByPlaceholder('My Awesome App').fill(name)
      await page.getByPlaceholder('My Awesome App').press('Enter')
      await page.getByText('Build Failed', { exact: true }).waitFor()
      await page.getByTitle('Back to Home').click()
      await page.getByPlaceholder(/dashboard that visualizes/).waitFor()
      return builds.at(-1)!
    }
    await page.waitForFunction(() => document.querySelector('[data-tour="component-lib"] [role="combobox"]')?.textContent === 'ShadCN')
    assert.equal(await composerTheme(), 'light', 'the app default fills the composer')

    // The gallery tags a card with its design system's mode, and none without one.
    const card = (title: string) => page.getByTitle(new RegExp(`^${title}`))
    assert.equal(await card('Shipment control tower').getByText(/^dark$/i).count(), 1)
    assert.equal(await card('Plain brief').getByText(/^(dark|light)$/i).count(), 0)

    // A starter whose design system is new: it is created and sets the mode.
    assert.equal(await loadStarter('Shipment control tower'), 'Starter loaded — edit anything, then Build')
    assert.equal(await designSystem.innerText(), 'Night Ops')
    assert.equal(await composerTheme(), 'dark')
    await notice.waitFor({ state: 'detached' })

    // A starter without a design system: the app default.
    assert.equal(await loadStarter('Plain brief'), 'Starter loaded — edit anything, then Build')
    assert.equal(await designSystem.innerText(), 'Design system')
    assert.equal(await composerTheme(), 'light')
    await notice.waitFor({ state: 'detached' })

    // The dark Coffee roaster starter with the user's light Roastery: the
    // saved system is used, and the notice names it and its mode.
    assert.equal(await loadStarter('Coffee roaster operations'), 'Starter loaded. Using your saved Roastery design system (light).')
    assert.equal(await designSystem.innerText(), 'Roastery')
    assert.equal(await composerTheme(), 'light')
    const first = await build('Roastery Light')
    assert.equal(first.theme_mode, 'light')
    assert.equal(first.settings.design_system, 'roastery')

    // Flipping the mode in the composer is what the build sends.
    await page.getByTitle('Preview components').click()
    const preview = page.getByRole('dialog', { name: 'Component Library Preview' })
    await preview.getByRole('button', { name: 'Dark' }).click()
    await page.keyboard.press('Escape')
    await preview.waitFor({ state: 'detached' })
    assert.equal(await composerTheme(), 'dark')
    await page.getByPlaceholder(/dashboard that visualizes/).fill('Another app')
    assert.equal(await designSystem.innerText(), 'Roastery')
    const second = await build('Roastery Dark')
    assert.equal(second.theme_mode, 'dark')
    assert.equal(second.settings.design_system, 'roastery')
    assert.deepEqual(errors, [])
    await page.close()
  })

  await t.test('preview unavailable: install warning, no ready notice, and Retry preview after a build and an edit', async subtest => {
    // The first-build install failure used to be dropped (the hook read only
    // data.type), and a preview that never came back still produced "Your
    // app is ready". The source and v0 are kept either way; without a
    // preview the project shows Retry preview, which calls /start.
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
    page.setDefaultTimeout(10_000)
    subtest.after(async () => {
      if (!page.isClosed()) {
        console.log('Preview-unavailable fixture errors:', errors, (await page.locator('body').innerText()).slice(0, 4000))
        await page.screenshot({ path: '/tmp/frontend-review-preview-unavailable-failure.png' })
        await page.close()
      }
    })
    const errors: string[] = []
    page.on('pageerror', (error: Error) => errors.push(error.message))
    type Ev = Record<string, unknown>
    const installWarning = 'npm install failed with exit code 1: npm ERR! code ENOTFOUND The build will continue and install again when it finishes.'
    const stopped = 'The preview server stopped (exit code 1) before it was ready. Retry the preview.'
    const head = (id: string): Ev[] => [
      { status: 'setup' },
      { type: 'step', status: 'setup', message: 'Installing dependencies...' },
      { status: 'warning', message: installWarning },
      { status: 'preview_ready', url: `http://localhost:3300/${id}`, project_id: id },
      { type: 'file_write', file: 'src/App.tsx' },
    ]
    const v0 = { status: 'version', version: { version: 0, kind: 'build' } }
    const builds: Record<string, { head: Ev[]; tail: Ev[] }> = {
      'Recover One': { head: head('recover-one'), tail: [v0, { status: 'restarting' }, { status: 'complete', project_id: 'recover-one' }] },
      'Broken One': {
        head: head('broken-one'),
        tail: [v0, { status: 'restarting' },
          { status: 'warning', message: 'npm install failed with exit code 1. Starting the preview with the dependencies already installed.' },
          { status: 'preview_unavailable', message: stopped }, { status: 'complete', project_id: 'broken-one' }],
      },
    }
    await page.addInitScript((scripts: Record<string, { head: Ev[]; tail: Ev[] }>) => {
      localStorage.setItem('no-code-frontend-builder-tour-completed', 'true')
      const w = window as unknown as { noCodeFrontendBuilder: unknown; __notes: string[][]; __release: (name: string) => void }
      w.__notes = []
      w.noCodeFrontendBuilder = { platform: 'darwin', showNotification: (title: string, body: string) => { w.__notes.push([title, body]) } }
      const gates: Record<string, () => void> = {}
      const opened: Record<string, Promise<void>> = {}
      for (const name of Object.keys(scripts)) opened[name] = new Promise<void>(resolve => { gates[name] = resolve })
      w.__release = (name: string) => gates[name]()
      const encode = (events: Ev[]) => new TextEncoder().encode(events.map(e => `data: ${JSON.stringify(e)}\n\n`).join(''))
      const fetch = window.fetch.bind(window)
      window.fetch = (input, init) => {
        if (!String(input).endsWith('/api/build/stream')) return fetch(input, init)
        const name = JSON.parse(String(init?.body)).name as string
        // Send everything up to the restart, then hold until the test releases it.
        return Promise.resolve(new Response(new ReadableStream({
          async start(controller) {
            controller.enqueue(encode(scripts[name].head))
            await opened[name]
            controller.enqueue(encode(scripts[name].tail))
            controller.close()
          },
        }), { headers: { 'Content-Type': 'text/event-stream' } }))
      }
    }, builds)
    const starts: string[] = []
    let failNextStart = true
    const chatSse = [
      { type: 'file_write', file: 'src/App.tsx' },
      { status: 'version', version: { version: 1, kind: 'edit' } },
      { status: 'restarting' },
      { status: 'warning', message: 'npm install failed with exit code 1. Starting the preview with the dependencies already installed.' },
      { status: 'preview_unavailable', message: stopped },
      { status: 'complete', changed: true },
    ].map(event => `data: ${JSON.stringify(event)}\n\n`).join('')
    // The next edit while the preview is still down: with no dev server the
    // backend restarts nothing, so the stream has no restart events at all.
    const noServerChatSse = [
      { type: 'file_write', file: 'src/Header.tsx' },
      { status: 'version', version: { version: 2, kind: 'edit' } },
      { status: 'complete', changed: true },
    ].map(event => `data: ${JSON.stringify(event)}\n\n`).join('')
    let chatCalls = 0
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown) => route.fulfill({ json: body, headers: cors })
      if (route.request().method() === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path === '/api/projects/broken-one/start') {
        starts.push(path)
        if (failNextStart) {
          failNextStart = false
          await route.fulfill({ status: 500, headers: cors, json: {
            error: 'npm install failed with exit code 1: npm ERR! code ENOTFOUND', type: 'InstallFailed',
            hint: 'Check your network connection and any npm proxy or registry settings, then retry the preview.',
          } })
        } else await json({ url: 'http://localhost:3300/broken-one', port: 3300, type: 'vite' })
      } else if (path === '/api/projects/broken-one/chat') {
        await route.fulfill({ body: chatCalls++ === 0 ? chatSse : noServerChatSse, contentType: 'text/event-stream', headers: cors })
      } else if (path.endsWith('/architecture/generate')) {
        await route.fulfill({ body: `data: ${JSON.stringify({ content: '# Doc', done: true })}\n\n`, contentType: 'text/event-stream', headers: cors })
      } else if (path === '/api/projects') await json([])
      else if (path.endsWith('/stop')) await json({ status: 'stopped' })
      else if (path.endsWith('/settings')) await json({ settings: DEFAULT_SETTINGS, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path.endsWith('/auth-status')) await json({ installed: true, logged_in: true })
      else if (path.endsWith('/history')) await json({ versions: [], current_version: null })
      else if (path.endsWith('/architecture')) await json({ content: null })
      else await json({ agents: [], starters: [], design_systems: [], routes: [], references: [], models: [], manualCount: 0, components: [] })
    })
    await page.route('http://localhost:330*/**', (route: Route) => route.fulfill({
      contentType: 'text/html', body: '<!doctype html><html><body><h1>Preview fixture</h1></body></html>',
    }))
    await page.goto(url)
    await page.getByRole('button', { name: 'I Understand and Accept' }).click()
    const startBuild = async (name: string) => {
      await page.getByPlaceholder(/dashboard that visualizes/).fill('A tiny test app')
      await page.getByRole('button', { name: /^Build/ }).click()
      await page.getByText('Name your project', { exact: true }).waitFor()
      await page.getByPlaceholder('My Awesome App').fill(name)
      await page.getByPlaceholder('My Awesome App').press('Enter')
    }
    const hasText = (text: string) => page.waitForFunction((t: string) => document.body.textContent?.includes(t), text)
    const notes = async (): Promise<string[][]> => page.evaluate(() => (window as unknown as { __notes: string[][] }).__notes)
    const panel = page.getByText('Source saved, preview unavailable', { exact: true })
    const preview = page.locator('iframe[title="Preview"]')
    const retry = page.getByRole('button', { name: 'Retry preview' })

    // Initial install failure, then the final restart recovers: the warning
    // is shown while building and the build ends ready.
    await startBuild('Recover One')
    await hasText(`⚠️ ${installWarning}`)
    await page.evaluate(() => (window as unknown as { __release: (n: string) => void }).__release('Recover One'))
    await page.waitForFunction(() => document.querySelector<HTMLIFrameElement>('iframe[title="Preview"]')?.src.includes('/recover-one'))
    assert.deepEqual(await notes(), [['✨ Your app is ready!', 'Recover One has been built. Come take a look!']])
    assert.equal(await panel.count(), 0)
    await page.getByTitle('Back to Home').click()
    await page.getByPlaceholder(/dashboard that visualizes/).waitFor()

    // Final failure: the build completes (source and v0 kept) but there is
    // no ready notification and no dead iframe, only Retry preview.
    await startBuild('Broken One')
    await hasText(`⚠️ ${installWarning}`)
    await page.evaluate(() => (window as unknown as { __release: (n: string) => void }).__release('Broken One'))
    await panel.waitFor()
    await page.getByText(stopped, { exact: true }).waitFor()
    assert.equal(await preview.count(), 0)
    const afterBuild = await notes()
    assert.deepEqual(afterBuild.at(-1), ['Preview unavailable', 'Broken One was saved, but its preview could not start. Open it to retry the preview.'])
    assert.equal(afterBuild.filter(([title]) => title === '✨ Your app is ready!').length, 1, 'only the recovered build was announced ready')
    // The empty chat panel beside it makes no "ready" claim either.
    await page.getByText('Ask Kiro to make changes, or use Retry preview.').waitFor()
    assert.equal(await page.getByText('Your app is ready!').count(), 0)

    // Retry goes through the existing start endpoint; a failed start shows its hint.
    await retry.click()
    await page.getByText(/Check your network connection and any npm proxy/).waitFor()
    assert.equal(await preview.count(), 0)
    await retry.click()
    await page.waitForFunction(() => document.querySelector<HTMLIFrameElement>('iframe[title="Preview"]')?.src.includes('/broken-one'))
    assert.equal(await panel.count(), 0)
    assert.deepEqual(starts, ['/api/projects/broken-one/start', '/api/projects/broken-one/start'])
    await page.getByText('Your app is ready!').waitFor()

    // The edit/restart path: the change is saved (v1), the restart warning is
    // shown, the preview is reported unavailable and can be retried.
    const composer = page.getByPlaceholder('Make the header blue...')
    await composer.fill('Make it blue')
    await page.getByTitle('Build', { exact: true }).click()
    await page.getByText(`⚠ Source saved, preview unavailable: ${stopped}`, { exact: true }).waitFor()
    await page.getByText('⚠ npm install failed with exit code 1. Starting the preview with the dependencies already installed.', { exact: true }).waitFor()
    await page.getByText('✓ Modified: App.tsx', { exact: true }).waitFor()
    await panel.waitFor()
    assert.equal(await preview.count(), 0)
    const afterEdit = await notes()
    assert.deepEqual(afterEdit.at(-1), ['Preview unavailable', 'Your changes were saved, but the preview could not restart.'])
    assert.equal(afterEdit.filter(([title]) => title === '✨ Updates complete!').length, 0)

    // Another edit without Retry: the stream carries no restart events, yet
    // the preview is still down, so the panel stays and nothing says ready.
    await composer.fill('Make it green')
    await page.getByTitle('Build', { exact: true }).click()
    await page.getByText('✓ Modified: Header.tsx', { exact: true }).waitFor()
    await panel.waitFor()
    assert.equal(await preview.count(), 0)
    const afterSecondEdit = await notes()
    assert.equal(afterSecondEdit.length, afterEdit.length + 1)
    assert.deepEqual(afterSecondEdit.at(-1), ['Preview unavailable', 'Your changes were saved, but the preview could not restart.'])
    assert.equal(afterSecondEdit.filter(([title]) => title === '✨ Updates complete!').length, 0)
    assert.equal(chatCalls, 2)
    await retry.click()
    await page.waitForFunction(() => document.querySelector<HTMLIFrameElement>('iframe[title="Preview"]')?.src.includes('/broken-one'))
    assert.equal(starts.length, 3)
    assert.deepEqual(errors, [])
    await page.close()
  })

  await t.test('documentation: a completed build starts generation in the background for that project', async subtest => {
    // Regression: onBuildComplete was captured when the build STARTED, on the
    // naming screen where currentProjectId is still null, so the background
    // generateArchitecture() exited on its first guard and nothing happened
    // until the user clicked the Documentation tab.
    const page = await browser.newPage()
    subtest.after(async () => { if (!page.isClosed()) await page.close() })
    const errors: string[] = []
    page.on('pageerror', (error: Error) => errors.push(error.message))
    await page.addInitScript(() => localStorage.setItem('no-code-frontend-builder-tour-completed', 'true'))
    const archRequests: string[] = []
    let archRequested: () => void = () => {}
    const archSeen = new Promise<void>(resolve => { archRequested = resolve })
    const buildSse = [
      { status: 'setup' },
      { status: 'preview_ready', url: 'http://localhost:3300/doc-one', project_id: 'doc-one' },
      { status: 'complete' },
    ].map(event => `data: ${JSON.stringify(event)}\n\n`).join('')
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown) => route.fulfill({ json: body, headers: cors })
      if (route.request().method() === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path === '/api/build/stream') {
        await route.fulfill({ body: buildSse, contentType: 'text/event-stream', headers: cors })
      } else if (path.endsWith('/architecture/generate')) {
        archRequests.push(path)
        archRequested()
        await route.fulfill({ body: `data: ${JSON.stringify({ content: '# Doc', done: true })}\n\n`, contentType: 'text/event-stream', headers: cors })
      } else if (path === '/api/projects') await json([])
      else if (path.endsWith('/settings')) await json({ settings: DEFAULT_SETTINGS, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path.endsWith('/auth-status')) await json({ installed: true, logged_in: true })
      else if (path.endsWith('/history')) await json({ versions: [], current_version: null })
      else if (path.endsWith('/architecture')) await json({ content: null })
      else await json({ agents: [], starters: [], design_systems: [], routes: [], references: [], models: [], manualCount: 0, components: [] })
    })
    await page.route('http://localhost:330*/**', (route: Route) => route.fulfill({
      contentType: 'text/html', body: '<!doctype html><html><body><h1>Preview fixture</h1></body></html>',
    }))
    await page.goto(url)
    await page.getByRole('button', { name: 'I Understand and Accept' }).click()
    await page.getByPlaceholder(/dashboard that visualizes/).fill('A tiny test app')
    await page.getByRole('button', { name: /^Build/ }).click()
    await page.getByText('Name your project', { exact: true }).waitFor()
    await page.getByPlaceholder('My Awesome App').fill('Doc One')
    await page.getByPlaceholder('My Awesome App').press('Enter')

    // The build completes; WITHOUT touching the Documentation tab, the
    // generation request must go out, addressed to the project just built.
    await Promise.race([
      archSeen,
      new Promise((_, reject) => setTimeout(() => reject(new Error('no architecture/generate request within 10s of build completion')), 10_000)),
    ])
    assert.deepEqual(archRequests, ['/api/projects/doc-one/architecture/generate'])
    assert.deepEqual(errors, [])
    await page.close()
  })

  await t.test('routes: Export deck and Capture all work without Present mode; the catch-all is captured; discovery failure can be retried', async subtest => {
    // Regression: navRoutes used to be fetched only inside enterPresentation(),
    // so Export deck opened on "Visits 0 pages" and Capture all logged "No
    // routes found" unless the user had entered Present mode first. The
    // catch-all comes from the parser as '/*' (with the slash) and must be
    // visited, while '/orders/:id' needs data and is skipped.
    const page = await browser.newPage({ viewport: { width: 1200, height: 800 } })
    subtest.after(async () => {
      if (!page.isClosed()) {
        console.log('Routes fixture errors:', errors, await page.locator('body').innerText())
        await page.close()
      }
    })
    const errors: string[] = []
    page.on('pageerror', (error: Error) => errors.push(error.message))
    await page.addInitScript(() => {
      localStorage.setItem('no-code-frontend-builder-tour-completed', 'true')
      const w = window as unknown as { noCodeFrontendBuilder: unknown; __captured: string[][]; __themes: unknown[]; __pdfHtml: string[]; __images: number }
      w.__captured = []
      w.__themes = []
      w.__pdfHtml = []
      w.__images = 0
      w.noCodeFrontendBuilder = {
        platform: 'darwin', isElectron: true, isWindows: false, isMac: true, isLinux: false,
        captureRoutes: async (req: { routes: string[]; theme?: unknown }) => {
          w.__captured.push(req.routes)
          w.__themes.push(req.theme)
          return { success: true, results: req.routes.map(route => ({ route, png: 'iVBORw0KGgo=', error: null, errors: [] })) }
        },
        renderPDF: async (html: string) => { w.__pdfHtml.push(html); return { success: true, data: 'JVBERi0=' } },
        // A 1x1 PNG standing in for the rendered mermaid diagram.
        renderImage: async () => { w.__images++; return { success: true, data: 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==' } },
        onCaptureProgress: () => () => {},
        cancelCapture: () => {},
        onPresentationKey: () => () => {},
      }
    })
    const routes = [
      { path: '/', component: 'Home', label: 'Home' },
      { path: '/orders', component: 'Orders', label: 'Orders' },
      { path: '/orders/:id', component: 'Order', label: 'Order', sample: '/orders/ord-1' },
      { path: '/products/:productId', component: 'Product', label: 'Product', sample: null },
      { path: '/*', component: 'NotFound', label: '*' },
      { path: '/old', component: 'Navigate', label: 'Old', redirect: true },
    ]
    let routeRequests = 0
    let failRoutes = false
    const bulkSaves: { route: string }[][] = []
    const retained: { route: string; filename: string }[] = []
    let partialSave = false
    const successfulLists: number[] = []
    const failedLists: number[] = []
    const zipCounts: number[] = []
    const exportSaves: string[] = []
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown) => route.fulfill({ json: body, headers: cors })
      if (route.request().method() === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path.endsWith('/shop/routes')) {
        routeRequests++
        if (failRoutes) await route.fulfill({ status: 500, json: { error: 'parser down' }, headers: cors })
        else await json({ routes })
      } else if (path === '/api/projects') await json([{ id: 'shop', name: 'shop' }])
      else if (path.endsWith('/settings')) await json({ settings: DEFAULT_SETTINGS, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path.endsWith('/start')) await json({ url: 'http://localhost:3300/shop' })
      else if (path.endsWith('/history')) await json({ versions: [], current_version: null })
      else if (path.endsWith('/auth-status')) await json({ installed: true, logged_in: true })
      else if (path.endsWith('/screenshots/bulk')) {
        const items = route.request().postDataJSON().items as { route: string }[]
        bulkSaves.push(items)
        // Re-capturing a route updates its thumbnail index but retains the old file for ZIP export.
        const accepted = partialSave ? items.slice(0, -1) : items
        const saved = accepted.map(({ route }, i) => ({ route, filename: `screenshot_manual_${retained.length + i + 1}.png` }))
        retained.push(...saved)
        await json({ status: 'saved', saved, failures: items.slice(accepted.length).map(({ route }) => ({ route, error: 'save failed' })) })
      } else if (path.endsWith('/shop/screenshots')) {
        if (partialSave) {
          failedLists.push(retained.length)
          await route.fulfill({ status: 503, json: { error: 'list unavailable' }, headers: cors })
        } else {
          successfulLists.push(retained.length)
          await json({ screenshots: retained, count: retained.length, manualCount: retained.length })
        }
      } else if (path.endsWith('/shop/screenshots-zip')) {
        zipCounts.push(retained.length)
        await route.fulfill({ contentType: 'application/zip', headers: { ...cors, 'content-disposition': 'attachment; filename="shop-mockups.zip"' }, body: '' })
      }
      else if (path.endsWith('/shop/architecture')) await json({ content: '# Shop Architecture\n\n## Overview\n\nA shop that sells things.\n\n```mermaid\ngraph TD\n  A[User] --> B[Shop]\n```\n\n| Part | Role |\n|---|---|\n| Cart | Holds items |\n' })
      else if (path.endsWith('/shop/exports')) {
        const { filename } = route.request().postDataJSON() as unknown as { filename: string }
        exportSaves.push(filename)
        await json({ filename, path: '/tmp/exports/x', bytes: 2048 })
      }
      else await json({ agents: [], starters: [], design_systems: [], routes: [], references: [], models: [], manualCount: 0, components: [], screenshots: [] })
    })
    await page.route('http://localhost:330*/**', (route: Route) => route.fulfill({
      contentType: 'text/html', body: '<!doctype html><html><body><h1>Preview fixture</h1></body></html>',
    }))
    await page.goto(url)
    await page.getByRole('button', { name: 'I Understand and Accept' }).click()
    await page.getByRole('button', { name: /^Projects/ }).click()
    await page.getByRole('button', { name: 'shop', exact: true }).click()
    await page.locator('iframe[title="Preview"]').waitFor()

    // The project setting says dark (DEFAULT_SETTINGS), but the preview
    // reports that it is showing light — e.g. index.html never set the dark
    // class. Screenshots must match the preview, not the setting.
    const previewFrame = () => page.frames().find((f: { url(): string }) => f.url().startsWith('http://localhost:330'))!
    await page.waitForFunction(() => !!document.querySelector('iframe[title="Preview"]'))
    await previewFrame().waitForLoadState()
    await previewFrame().evaluate(() => parent.postMessage({ type: 'ncfb:theme-changed', dark: false }, '*'))

    // (1) Opening the project is enough: the deck dialog knows the pages.
    //     Of six routes: '/orders/:id' is visited at its sample URL, the
    //     ':productId' route (no sample) is named as skipped, and the
    //     redirect is not a page at all.
    await page.getByTitle('Actions').click()
    await page.getByRole('button', { name: /Export deck/ }).click()
    await page.getByText(/Visits 4 pages/).waitFor()
    await page.getByText(/1 dynamic route skipped/).waitFor()
    await page.getByText('/products/:productId', { exact: true }).waitFor()
    assert.ok(routeRequests >= 1, 'routes were discovered without Present mode')
    const exportButton = page.getByRole('dialog').getByRole('button', { name: /^Export/ })
    assert.equal(await exportButton.isDisabled(), false)

    // PDF has no speaker notes: picking it disables (and unticks) the option;
    // PowerPoint gives it back. The project's Documentation is offered and on
    // by default, and ends up in the PDF — text, table and the rendered diagram.
    const dialog = page.getByRole('dialog')
    const assertScreenshotExport = async (count: number) => {
      assert.equal(retained.length, count, 'fixture confirmed retained files')
      await page.getByTitle('Actions').click()
      const menu = page.getByRole('button', { name: /^Export Screenshots/ })
      const label = `Export Screenshots (${count})`
      // Deck save and screenshot persistence can finish independently.
      await menu.filter({ hasText: label }).waitFor({ timeout: 2000 }).catch(() => {})
      assert.equal((await menu.innerText()).trim(), label, 'screenshot menu must count confirmed files')
      const [download] = await Promise.all([page.waitForEvent('download', { timeout: 5000 }), menu.click()])
      assert.equal(download.suggestedFilename(), 'shop-mockups.zip')
      assert.equal(zipCounts.at(-1), count)
      await page.getByText(`✓ ${count} mockups exported as ZIP`, { exact: true }).waitFor({ timeout: 2000 })
    }
    // Appearance starts at what the preview is showing.
    assert.equal(await dialog.getByRole('button', { name: 'Light', exact: true }).getAttribute('aria-pressed'), 'true')
    const notes = dialog.getByRole('checkbox', { name: /Speaker notes/ })
    const docs = dialog.getByRole('checkbox', { name: /Documentation/ })
    await docs.waitFor()
    assert.equal(await notes.isChecked(), true)
    await dialog.getByRole('button', { name: 'PDF', exact: true }).click()
    assert.equal(await notes.isDisabled(), true)
    assert.equal(await notes.isChecked(), false)
    assert.equal(await docs.isChecked(), true)
    await exportButton.click()
    await dialog.getByText('shop.pdf', { exact: true }).waitFor()
    const pdfHtml = await page.evaluate(() => (window as unknown as { __pdfHtml: string[] }).__pdfHtml)
    assert.equal(pdfHtml.length, 1)
    for (const needle of ['Documentation', 'Shop Architecture', 'A shop that sells things.', 'Holds items']) assert.ok(pdfHtml[0].includes(needle), `PDF lacks "${needle}"`)
    assert.equal(await page.evaluate(() => (window as unknown as { __images: number }).__images), 1, 'the mermaid diagram was rendered once')
    assert.deepEqual(exportSaves, ['shop.pdf'])
    assert.deepEqual(await page.evaluate(() => (window as unknown as { __themes: unknown[] }).__themes), ['light'], 'deck captured in the preview scheme')
    await dialog.getByRole('button', { name: 'Export another' }).click()
    await dialog.getByRole('button', { name: 'PowerPoint (.pptx)', exact: true }).click()
    assert.equal(await notes.isDisabled(), false)
    assert.equal(await notes.isChecked(), true)
    await page.keyboard.press('Escape')
    await assertScreenshotExport(4) // Deck-only: no standalone capture or project reopen to refresh the badge.
    await page.evaluate(() => { const w = window as unknown as { __captured: string[][]; __themes: unknown[] }; w.__captured = []; w.__themes = [] })
    bulkSaves.length = 0

    // (2) Capture all visits the same four paths — the sample URL for the
    //     dynamic route, '/*' for the catch-all — and names the skipped one.
    //     What it persists is keyed by ROUTE, so the flow map finds the thumbnail.
    await page.getByTitle('Actions').click()
    await page.getByRole('button', { name: 'Capture all pages', exact: true }).click()
    await page.getByText(/Captured 4\/4 pages · 1 dynamic route skipped \(\/products\/:productId\)/).waitFor()
    const captured = await page.evaluate(() => (window as unknown as { __captured: string[][] }).__captured)
    assert.deepEqual(captured, [['/', '/orders', '/orders/ord-1', '/*']])
    assert.deepEqual(await page.evaluate(() => (window as unknown as { __themes: unknown[] }).__themes), ['light'], 'Capture all uses the preview scheme, not the dark project setting')
    assert.deepEqual(bulkSaves.map(items => items.map(i => i.route)), [['/', '/orders', '/orders/:id', '/*']])
    await assertScreenshotExport(8)
    await page.getByTitle('Actions').click()
    await page.getByRole('button', { name: 'Capture all pages', exact: true }).click()
    await page.getByText(/Captured 4\/4 pages · 1 dynamic route skipped/).nth(1).waitFor()
    await assertScreenshotExport(12)

    for (const [format, filename, count] of [
      ['PowerPoint (.pptx)', 'shop.pptx', 16], ['PDF', 'shop.pdf', 19],
    ] as const) {
      partialSave = format === 'PDF' // Four captured, only three persisted on this last export.
      await page.getByTitle('Actions').click()
      await page.getByRole('button', { name: /Export deck/ }).click()
      await dialog.getByRole('button', { name: format, exact: true }).click()
      await exportButton.click()
      await dialog.getByText(filename, { exact: true }).waitFor()
      await page.keyboard.press('Escape')
      await assertScreenshotExport(count)
      partialSave = false
    }
    assert.deepEqual(zipCounts, [4, 8, 12, 16, 19])
    for (const count of [4, 8, 12, 16]) assert.ok(successfulLists.includes(count), `list confirmed ${count} retained files`)
    assert.deepEqual(failedLists, [19], 'only the final PDF refresh fails; its bulk response confirms three new files')

    // (3) When discovery fails, the dialog says so and offers a retry that
    //     recovers once the backend answers again.
    failRoutes = true
    await page.getByTitle('Actions').click()
    await page.getByRole('button', { name: /Export deck/ }).click()
    await page.getByText(/Couldn't find any pages/).waitFor()
    assert.equal(await exportButton.isDisabled(), true)
    failRoutes = false
    await page.getByRole('dialog').getByRole('button', { name: 'Try again' }).click()
    await page.getByText(/Visits 4 pages/).waitFor()
    assert.equal(await exportButton.isDisabled(), false)
    await page.keyboard.press('Escape')
    assert.deepEqual(errors, [])
    await page.close()
  })

  await t.test('exports: the ZIP export shows a building row, reports download preparation, and surfaces the backend error', async subtest => {
    // Exports used an <a download> pointing at the API, which cannot show
    // progress or a non-2xx body, so a slow export "did nothing".
    const page = await browser.newPage({ viewport: { width: 1200, height: 800 } })
    subtest.after(async () => {
      if (!page.isClosed()) {
        console.log('Exports fixture errors:', errors, (await page.locator('body').innerText()).slice(0, 3000))
        await page.close()
      }
    })
    const errors: string[] = []
    page.on('pageerror', (error: Error) => errors.push(error.message))
    await page.addInitScript(() => {
      localStorage.setItem('no-code-frontend-builder-tour-completed', 'true')
      // Record programmatic downloads instead of letting the browser perform them.
      const w = window as unknown as { __downloads: string[] }
      w.__downloads = []
      const click = HTMLAnchorElement.prototype.click
      HTMLAnchorElement.prototype.click = function (this: HTMLAnchorElement) {
        if (this.download) { w.__downloads.push(this.download); return }
        return click.call(this)
      }
    })
    let zipMode: 'slow-ok' | 'fail' = 'slow-ok'
    let releaseZip: () => void = () => {}
    let releaseHandoff: () => void = () => {}
    let handoffFails = false
    const chatMessages: string[] = []
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown) => route.fulfill({ json: body, headers: cors })
      if (route.request().method() === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path.endsWith('/export-zip')) {
        if (zipMode === 'fail') await route.fulfill({ status: 500, json: { error: 'Failed to create ZIP: disk full' }, headers: cors })
        else {
          await new Promise<void>(resolve => { releaseZip = resolve })
          await route.fulfill({ body: 'PK\u0003\u0004', contentType: 'application/zip', headers: cors })
        }
      } else if (path.endsWith('/generate-handoff')) {
        await new Promise<void>(resolve => { releaseHandoff = resolve })
        const event = handoffFails ? { error: 'Generation failed: kiro-cli exited 1' }
          : { status: 'complete', files: ['HANDOFF.md', '.kiro/steering/project.md', 'TRANSCRIPT.md'] }
        await route.fulfill({ body: `data: ${JSON.stringify(event)}\n\n`, contentType: 'text/event-stream', headers: cors })
      } else if (path.endsWith('/chat')) {
        chatMessages.push((route.request().postDataJSON() as unknown as { message: string }).message)
        const sse = [{ type: 'file_write', file: 'src/App.tsx' }, { status: 'complete', changed: true }]
        await route.fulfill({ body: sse.map(e => `data: ${JSON.stringify(e)}\n\n`).join(''), contentType: 'text/event-stream', headers: cors })
      } else if (path.endsWith('/transcript')) await json({ markdown: '# shop transcript\n' })
      else if (path === '/api/projects') await json([{ id: 'shop', name: 'shop' }])
      else if (path.endsWith('/settings')) await json({ settings: DEFAULT_SETTINGS, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path.endsWith('/start')) await json({ url: 'http://localhost:3300/shop' })
      else if (path.endsWith('/history')) await json({ versions: [], current_version: null })
      else if (path.endsWith('/auth-status')) await json({ installed: true, logged_in: true })
      else await json({ agents: [], starters: [], design_systems: [], routes: [], references: [], models: [], manualCount: 0, components: [], screenshots: [] })
    })
    await page.route('http://localhost:330*/**', (route: Route) => route.fulfill({
      contentType: 'text/html', body: '<!doctype html><html><body><h1>Preview fixture</h1></body></html>',
    }))
    await page.goto(url)
    await page.getByRole('button', { name: 'I Understand and Accept' }).click()
    await page.getByRole('button', { name: /^Projects/ }).click()
    await page.getByRole('button', { name: 'shop', exact: true }).click()
    await page.locator('iframe[title="Preview"]').waitFor()
    const downloads = () => page.evaluate(() => (window as unknown as { __downloads: string[] }).__downloads)

    // Slow success: a building row is visible while the backend works, then
    // the renderer dispatches the download and removes the building row.
    const buildingRow = () => page.getByText('Export source code as ZIP…', { exact: true })
    const prepared = page.getByText('Prepared shop.zip for download', { exact: true })
    await page.getByTitle('Actions').click()
    await page.getByRole('button', { name: 'Export source code as ZIP', exact: true }).click()
    await buildingRow().waitFor()
    assert.deepEqual(await downloads(), [])
    assert.equal(await prepared.count(), 0)
    releaseZip()
    await prepared.waitFor()
    assert.deepEqual(await downloads(), ['shop.zip'])
    assert.equal(await buildingRow().count(), 0)

    // Failure leaves only the previous prepared entry and download dispatch.
    zipMode = 'fail'
    await page.getByTitle('Actions').click()
    await page.getByRole('button', { name: 'Export source code as ZIP', exact: true }).click()
    await page.getByText('Export source code as ZIP failed: Failed to create ZIP: disk full', { exact: true }).waitFor()
    assert.equal(await prepared.count(), 1)
    assert.equal(await buildingRow().count(), 0)
    assert.deepEqual(await downloads(), ['shop.zip'])

    // Generate handoff bundle: minutes of SSE generation. It is a side run
    // beside the chat, so its progress and result are a notification, not
    // chat entries that make the chat look busy, and it leaves a hidden chat
    // hidden.
    await page.getByTitle('Actions').click()
    // The standalone HTML export was removed: it never produced a file that
    // opens on its own.
    assert.equal(await page.getByRole('button', { name: /standalone HTML/i }).count(), 0)
    const chatPanel = page.locator('#chat-panel')
    const notice = page.getByRole('status').filter({ hasText: /handoff bundle/i })
    await page.getByRole('button', { name: 'Hide chat', exact: true }).click()
    await chatPanel.waitFor({ state: 'hidden' })
    await page.getByTitle('Actions').click()
    await page.getByRole('button', { name: 'Generate handoff bundle', exact: true }).click()
    await notice.getByText('Generating handoff bundle…', { exact: true }).waitFor()
    await notice.getByText('This takes a few minutes. You can keep chatting.', { exact: true }).waitFor()
    assert.equal(await chatPanel.isVisible(), false, 'a hidden chat stays hidden')

    // Chatting while it runs works: the composer is enabled, the edit
    // completes, and the handoff notice stays up and out of the chat log.
    await page.getByRole('button', { name: 'Show chat', exact: true }).click()
    const composer = page.getByPlaceholder('Make the header blue...')
    assert.equal(await composer.isDisabled(), false)
    await composer.fill('Make the header blue')
    await page.getByTitle('Build', { exact: true }).click()
    await page.getByText('✓ Modified: App.tsx', { exact: true }).waitFor()
    assert.deepEqual(chatMessages, ['Make the header blue'])
    assert.equal(await notice.isVisible(), true)
    assert.equal(await chatPanel.getByText(/handoff/i).count(), 0)
    await page.getByTitle('Actions').click()
    assert.equal(await page.getByRole('button', { name: 'Generate handoff bundle', exact: true }).isDisabled(), true)
    await page.keyboard.press('Escape')

    releaseHandoff()
    await notice.getByText('Handoff bundle ready', { exact: true }).waitFor()
    await notice.getByText('Created HANDOFF.md, .kiro/steering/project.md, TRANSCRIPT.md', { exact: true }).waitFor()
    assert.equal(await chatPanel.getByText(/handoff|Created HANDOFF/i).count(), 0)
    await page.getByRole('button', { name: 'Dismiss handoff notice', exact: true }).click()
    assert.equal(await notice.count(), 0)

    // A failure is an alert that stays until dismissed, also outside the chat.
    handoffFails = true
    await page.getByTitle('Actions').click()
    await page.getByRole('button', { name: 'Generate handoff bundle', exact: true }).click()
    await notice.getByText('Generating handoff bundle…', { exact: true }).waitFor()
    releaseHandoff()
    const failure = page.getByRole('alert').filter({ hasText: 'Handoff bundle failed' })
    await failure.getByText('Generation failed: kiro-cli exited 1', { exact: true }).waitFor()
    assert.equal(await chatPanel.getByText(/Generation failed/).count(), 0)
    await page.getByRole('button', { name: 'Dismiss handoff notice', exact: true }).click()
    assert.equal(await failure.count(), 0)

    // The handoff item explains what it writes on hover.
    await page.getByTitle('Actions').click()
    await page.getByRole('button', { name: 'Generate handoff bundle', exact: true }).hover()
    await page.getByRole('tooltip').getByText(/Writes HANDOFF\.md .* Kiro IDE\. Takes a few minutes\. You can keep chatting while it runs\./).waitFor()

    // The transcript downloads as a Markdown file. It used to go to the
    // clipboard, which the desktop app's permission policy denies.
    await page.getByRole('button', { name: 'Download transcript', exact: true }).click()
    await page.getByText('📋 Transcript saved as shop-transcript.md', { exact: true }).waitFor()
    assert.deepEqual(await downloads(), ['shop.zip', 'shop-transcript.md'])
    assert.equal(await page.getByRole('button', { name: /Copy transcript/ }).count(), 0)
    assert.deepEqual(errors, [])
    await page.close()
  })

  await t.test('chat panel: Hide chat gives the preview the full width, is remembered, keeps ⋯ in the toolbar, and anything sent to the chat shows it again', async subtest => {
    const page = await browser.newPage({ viewport: { width: 1200, height: 800 } })
    subtest.after(async () => {
      if (!page.isClosed()) {
        console.log('Chat toggle fixture errors:', errors, (await page.locator('body').innerText()).slice(0, 3000))
        await page.close()
      }
    })
    const errors: string[] = []
    page.on('pageerror', (error: Error) => errors.push(error.message))
    await page.addInitScript(() => {
      localStorage.setItem('no-code-frontend-builder-tour-completed', 'true')
      // Swallow programmatic downloads.
      HTMLAnchorElement.prototype.click = function (this: HTMLAnchorElement) {}
    })
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown) => route.fulfill({ json: body, headers: cors })
      if (route.request().method() === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path.endsWith('/export-zip')) {
        await route.fulfill({ body: 'PK\u0003\u0004', contentType: 'application/zip', headers: cors })
      } else if (path.endsWith('/screenshot')) await json({ screenshot: { filename: 'pasted.png' } })
      else if (path === '/api/projects') await json([{ id: 'shop', name: 'shop' }])
      else if (path.endsWith('/settings')) await json({ settings: DEFAULT_SETTINGS, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path.endsWith('/start')) await json({ url: 'http://localhost:3300/shop' })
      else if (path.endsWith('/history')) await json({ versions: [], current_version: null })
      else if (path.endsWith('/auth-status')) await json({ installed: true, logged_in: true })
      else await json({ agents: [], starters: [], design_systems: [], routes: [], references: [], models: [], manualCount: 0, components: [], screenshots: [] })
    })
    await page.route('http://localhost:330*/**', (route: Route) => route.fulfill({
      contentType: 'text/html', body: '<!doctype html><html><body><h1>Preview fixture</h1></body></html>',
    }))
    const openShop = async () => {
      await page.getByRole('button', { name: 'I Understand and Accept' }).click()
      await page.getByRole('button', { name: /^Projects/ }).click()
      await page.getByRole('button', { name: 'shop', exact: true }).click()
      await page.locator('iframe[title="Preview"]').waitFor()
    }
    await page.goto(url)
    await openShop()
    const chatPanel = page.locator('#chat-panel')
    const previewWidth = async () => (await page.locator('iframe[title="Preview"]').boundingBox())?.width ?? 0
    const withChat = await previewWidth()

    // Hide: the panel goes and the preview takes its 400 px.
    const hide = page.getByRole('button', { name: 'Hide chat', exact: true })
    assert.equal(await hide.getAttribute('aria-expanded'), 'true')
    assert.equal(await hide.getAttribute('aria-controls'), 'chat-panel')
    await hide.click()
    await chatPanel.waitFor({ state: 'hidden' })
    const show = page.getByRole('button', { name: 'Show chat', exact: true })
    assert.equal(await show.getAttribute('aria-expanded'), 'false')
    const fullWidth = await previewWidth()
    assert.ok(fullWidth >= withChat + 380, `preview ${withChat}px -> ${fullWidth}px`)

    // Remembered across a reload.
    await page.reload()
    await openShop()
    await show.waitFor()
    assert.equal(await chatPanel.isVisible(), false)

    // ⋯ moved to the toolbar; choosing an action shows the chat with its result.
    await page.getByTitle('Actions').click()
    await page.getByRole('button', { name: 'Export source code as ZIP', exact: true }).click()
    await chatPanel.waitFor()
    await page.getByText('Prepared shop.zip for download', { exact: true }).waitFor()
    assert.equal(await page.getByTitle('Actions').count(), 1)

    // A pasted screenshot is attached to the chat, so it shows a hidden chat too.
    await page.getByRole('button', { name: 'Hide chat', exact: true }).click()
    await chatPanel.waitFor({ state: 'hidden' })
    await page.evaluate(() => {
      const png = Uint8Array.from(atob('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII='), c => c.charCodeAt(0))
      const data = new DataTransfer()
      data.items.add(new File([png], 'shot.png', { type: 'image/png' }))
      window.dispatchEvent(new ClipboardEvent('paste', { clipboardData: data }))
    })
    await chatPanel.waitFor()
    await page.getByRole('button', { name: 'Remove attachment' }).first().waitFor()

    // Hide and show by hand: back to the original layout.
    await page.getByRole('button', { name: 'Hide chat', exact: true }).click()
    await chatPanel.waitFor({ state: 'hidden' })
    await page.getByRole('button', { name: 'Show chat', exact: true }).click()
    await chatPanel.waitFor()
    assert.ok(Math.abs(await previewWidth() - withChat) <= 2, 'the preview returns to its width beside the chat')
    assert.deepEqual(errors, [])
    await page.close()
  })

  await t.test('device menu: one frame per device and full width to reset', async subtest => {
    const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } })
    const errors: string[] = []
    subtest.after(async () => { if (!page.isClosed()) await page.close() })
    page.on('pageerror', (error: Error) => errors.push(error.message))
    await page.addInitScript(() => localStorage.setItem('no-code-frontend-builder-tour-completed', 'true'))
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown) => route.fulfill({ json: body, headers: cors })
      if (route.request().method() === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path.endsWith('/settings')) await json({ settings: DEFAULT_SETTINGS, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path === '/api/projects') await json([{ id: 'shop', name: 'shop' }])
      else if (path.endsWith('/start')) await json({ url: 'http://localhost:3300/shop' })
      else if (path.endsWith('/history')) await json({ versions: [], current_version: null })
      else if (path.endsWith('/auth-status')) await json({ installed: true, logged_in: true })
      else await json({ agents: [], starters: [], design_systems: [], routes: [], references: [], models: [], manualCount: 0, components: [], screenshots: [] })
    })
    await page.route('http://localhost:330*/**', (route: Route) => route.fulfill({
      contentType: 'text/html', body: '<!doctype html><html><body><h1>Preview fixture</h1></body></html>',
    }))
    await page.goto(url)
    await page.getByRole('button', { name: 'I Understand and Accept' }).click().catch(() => {})
    await page.getByRole('button', { name: /^Projects/ }).click()
    await page.getByRole('button', { name: 'shop', exact: true }).click()
    const preview = page.locator('iframe[title="Preview"]')
    await preview.waitFor()
    const width = async () => Math.round((await preview.boundingBox())!.width)
    const menu = page.getByRole('combobox', { name: 'Device' })
    const pick = async (name: RegExp) => {
      await menu.click()
      await page.getByRole('option', { name }).click()
      await page.waitForTimeout(400) // the preview animates its width
    }

    // The old width buttons are gone; the menu is the one device control.
    assert.equal(await page.getByRole('button', { name: /width$/ }).count(), 0)
    assert.equal(await page.getByRole('combobox', { name: 'Device frame' }).count(), 0)
    assert.match(await menu.innerText(), /Device/)
    const full = await width()
    assert.ok(full > 800, `full width by default, got ${full}`)

    await menu.click()
    assert.deepEqual((await page.getByRole('option').allTextContents()), [
      'Full width', 'Phone frame375 × 800', 'Tablet frame768 × 1024', 'Laptop frame1280 × 800',
    ])
    await page.keyboard.press('Escape')
    for (const [label, w, h] of [['Phone frame', 375, 800], ['Tablet frame', 768, 1024], ['Laptop frame', 1280, 800]] as const) {
      await pick(new RegExp(`^${label}`))
      const box = await preview.boundingBox()
      assert.deepEqual([box!.width, box!.height], [w, h])
      assert.ok(await preview.evaluate((node: HTMLElement) => node.parentElement!.clientHeight >= node.clientHeight))
      await page.getByText(`${label} — ${w}×${h}`, { exact: true }).waitFor()
      assert.match(await menu.innerText(), new RegExp(label))
    }

    await pick(/^Full width/)
    assert.equal(await page.getByText(/frame — \d+×\d+/).count(), 0)
    assert.equal(await width(), full)
    assert.deepEqual(errors, [])
    await page.close()
  })

  await t.test('builder theme: header control, settings round-trip, localStorage pre-paint, follows system by default, distinct from the preview override', async subtest => {
    const page = await browser.newPage({ viewport: { width: 1400, height: 900 } })
    subtest.after(async () => {
      if (!page.isClosed()) {
        console.log('Theme fixture errors:', errors, (await page.locator('body').innerText()).slice(0, 2000))
        await page.close()
      }
    })
    const errors: string[] = []
    page.on('pageerror', (error: Error) => errors.push(error.message))
    await page.addInitScript(() => localStorage.setItem('no-code-frontend-builder-tour-completed', 'true'))
    let stored = { ...DEFAULT_SETTINGS }
    const saves: string[] = []
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown) => route.fulfill({ json: body, headers: cors })
      if (route.request().method() === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path === '/api/settings' && route.request().method() === 'PUT') {
        const body = route.request().postDataJSON() as unknown as { builder_theme: typeof DEFAULT_SETTINGS.builder_theme }
        stored = { ...stored, builder_theme: body.builder_theme }
        saves.push(body.builder_theme)
        await json({ settings: stored })
      } else if (path.endsWith('/settings')) await json({ settings: stored, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path === '/api/projects') await json([{ id: 'shop', name: 'shop' }])
      else if (path.endsWith('/start')) await json({ url: 'http://localhost:3300/shop' })
      else if (path.endsWith('/history')) await json({ versions: [], current_version: null })
      else if (path.endsWith('/auth-status')) await json({ installed: true, logged_in: true })
      else await json({ agents: [], starters: [], design_systems: [], routes: [], references: [], models: [], manualCount: 0, components: [], screenshots: [] })
    })
    await page.route('http://localhost:330*/**', (route: Route) => route.fulfill({
      contentType: 'text/html', body: '<!doctype html><html><body><h1>Preview fixture</h1></body></html>',
    }))
    const htmlClass = () => page.evaluate(() => document.documentElement.className)
    const bodyBg = () => page.evaluate(() => getComputedStyle(document.body).backgroundColor)
    const luminance = (rgb: string) => { const [r, g, b] = rgb.match(/\d+/g)!.map(Number); return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255 }

    // Default is 'system': with no stored value the builder follows the OS.
    await page.emulateMedia({ colorScheme: 'light' })
    await page.goto(url)
    await page.getByRole('button', { name: 'I Understand and Accept' }).click()
    assert.match(await htmlClass(), /\blight\b/)
    assert.ok(luminance(await bodyBg()) > 0.8, `light body, got ${await bodyBg()}`)
    await page.emulateMedia({ colorScheme: 'dark' })
    await page.waitForFunction(() => document.documentElement.classList.contains('dark'))
    assert.ok(luminance(await bodyBg()) < 0.2, `dark body, got ${await bodyBg()}`)

    // The header control persists through the settings API and flips <html>.
    const control = page.getByRole('combobox', { name: 'Builder theme' })
    await control.click()
    await page.getByRole('option', { name: 'Light' }).click()
    await page.waitForFunction(() => document.documentElement.classList.contains('light'))
    await page.waitForFunction(() => localStorage.getItem('no-code-frontend-builder-theme') === 'light')
    assert.deepEqual(saves, ['light'])
    assert.ok(luminance(await bodyBg()) > 0.8)

    // Reload under a dark OS: the localStorage mirror wins before the API answers.
    await page.emulateMedia({ colorScheme: 'dark' })
    await page.reload()
    assert.match(await htmlClass(), /\blight\b/)
    await page.getByRole('button', { name: 'I Understand and Accept' }).click().catch(() => {})

    // Distinct from the preview override: both exist by different names, and
    // the override does not change the builder's class.
    await page.getByRole('button', { name: /^Projects/ }).click()
    await page.getByRole('button', { name: 'shop', exact: true }).click()
    await page.locator('iframe[title="Preview"]').waitFor()
    assert.equal(await page.getByRole('combobox', { name: 'Builder theme' }).count(), 1)
    const override = page.locator('[data-tour="theme-override"]')
    await override.waitFor()
    await override.click()
    await page.waitForTimeout(100)
    assert.equal(await override.getAttribute('aria-pressed'), 'true')
    assert.match(await htmlClass(), /\blight\b/, 'preview override must not touch the builder theme')

    // The settings dialog exposes the same preference.
    await page.getByTitle('Back to Home').click()
    await page.getByRole('button', { name: 'Default settings' }).click()
    const inDialog = page.getByRole('dialog').getByRole('combobox', { name: 'Builder appearance' })
    await inDialog.click()
    await page.getByRole('option', { name: 'Dark' }).click()
    await page.getByRole('dialog').getByRole('button', { name: /^Save/ }).click()
    await page.waitForFunction(() => document.documentElement.classList.contains('dark'))
    assert.deepEqual(saves, ['light', 'dark'])
    assert.deepEqual(errors, [])
    await page.close()
  })

  await t.test('tool trust: All tools (experimental) is gated behind a confirmation', async subtest => {
    const page = await browser.newPage({ viewport: { width: 1400, height: 900 } })
    subtest.after(async () => { if (!page.isClosed()) await page.close() })
    const errors: string[] = []
    page.on('pageerror', (error: Error) => errors.push(error.message))
    await page.addInitScript(() => localStorage.setItem('no-code-frontend-builder-tour-completed', 'true'))
    let stored = { ...DEFAULT_SETTINGS }
    const saves: string[] = []
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown) => route.fulfill({ json: body, headers: cors })
      if (route.request().method() === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path === '/api/settings' && route.request().method() === 'PUT') {
        const body = route.request().postDataJSON() as unknown as { tool_trust: string }
        stored = { ...stored, tool_trust: body.tool_trust as typeof stored.tool_trust }
        saves.push(body.tool_trust)
        await json({ settings: stored })
      } else if (path.endsWith('/settings')) await json({ settings: stored, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path === '/api/projects') await json([])
      else if (path.endsWith('/auth-status')) await json({ installed: true, logged_in: true })
      else await json({ agents: [], starters: [], design_systems: [], routes: [], references: [], models: [], manualCount: 0, components: [], screenshots: [] })
    })
    await page.goto(url)
    await page.getByRole('button', { name: 'I Understand and Accept' }).click()
    await page.getByRole('button', { name: 'Default settings' }).click()
    const settings = page.getByRole('dialog', { name: 'Default settings' })
    await settings.waitFor()

    // Choosing the experimental preset opens a confirmation instead of applying it.
    await settings.getByText('All tools (experimental)').click()
    const confirm = page.getByRole('dialog', { name: 'Turn on All tools (experimental)?' })
    await confirm.waitFor()
    await confirm.getByRole('button', { name: 'Cancel' }).click()
    await confirm.waitFor({ state: 'detached' })

    // Cancelling left it unapplied: selecting again re-opens the confirmation
    // (a checked radio would not), and this time we accept.
    await settings.getByText('All tools (experimental)').click()
    const confirm2 = page.getByRole('dialog', { name: 'Turn on All tools (experimental)?' })
    await confirm2.waitFor()
    await confirm2.getByRole('button', { name: 'Turn on' }).click()
    await confirm2.waitFor({ state: 'detached' })

    await settings.getByRole('button', { name: /^Save/ }).click()
    await page.waitForFunction(() => true)
    assert.deepEqual(saves, ['all_tools'], 'only the confirmed choice is saved')
    assert.deepEqual(errors, [])
    await page.close()
  })

  await t.test('project settings: a save sends only the changed fields, never the trust read when the project opened', async subtest => {
    // The project's settings were read when it opened. If its folder is
    // replaced outside the app afterwards, the backend narrows the trust, so
    // saving an unrelated field must not send the earlier All tools and agent
    // back as a new grant.
    const page = await browser.newPage({ viewport: { width: 1400, height: 900 } })
    subtest.after(async () => { if (!page.isClosed()) await page.close() })
    const errors: string[] = []
    page.on('pageerror', (error: Error) => errors.push(error.message))
    await page.addInitScript(() => localStorage.setItem('no-code-frontend-builder-tour-completed', 'true'))
    const opened = { ...DEFAULT_SETTINGS, tool_trust: 'all_tools' as const, agent: 'builder' }
    const puts: Record<string, unknown>[] = []
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown) => route.fulfill({ json: body, headers: cors })
      if (route.request().method() === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path === '/api/projects/shop/settings' && route.request().method() === 'PUT') {
        const body = route.request().postDataJSON() as Record<string, unknown>
        puts.push(body)
        // The backend merges the patch over its current values: the defaults.
        await json({ settings: { ...DEFAULT_SETTINGS, ...body } })
      } else if (path === '/api/projects/shop/settings') await json({ settings: opened })
      else if (path.endsWith('/settings')) await json({ settings: DEFAULT_SETTINGS, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path === '/api/projects') await json([{ id: 'shop', name: 'shop' }])
      else if (path.endsWith('/start')) await json({ url: 'http://localhost:3300/shop' })
      else if (path.endsWith('/history')) await json({ versions: [], current_version: null })
      else if (path.endsWith('/auth-status')) await json({ installed: true, logged_in: true })
      else await json({ agents: [], starters: [], design_systems: [], routes: [], references: [], models: [], manualCount: 0, components: [], screenshots: [] })
    })
    await page.route('http://localhost:330*/**', (route: Route) => route.fulfill({
      contentType: 'text/html', body: '<!doctype html><html><body><h1>Preview fixture</h1></body></html>',
    }))
    await page.goto(url)
    await page.getByRole('button', { name: 'I Understand and Accept' }).click()
    await page.getByRole('button', { name: /^Projects/ }).click()
    await page.getByRole('button', { name: 'shop', exact: true }).click()
    await page.locator('iframe[title="Preview"]').waitFor()

    await page.getByRole('button', { name: 'Project settings' }).click()
    const settings = page.getByRole('dialog', { name: /^Project settings/ })
    await settings.waitFor()
    await settings.getByLabel('Enabled').uncheck()
    const saved = page.waitForRequest((request: { method(): string; url(): string }) =>
      request.method() === 'PUT' && request.url().endsWith('/api/projects/shop/settings'))
    await settings.getByRole('button', { name: /^Save/ }).click()
    await saved
    await settings.waitFor({ state: 'detached' })

    assert.deepEqual(puts, [{ reflection: { enabled: false, max_iterations: 3 } }],
      'only the changed field is sent; the trust and agent read at open are not')
    assert.deepEqual(errors, [])
    await page.close()
  })

  await t.test('project settings: a trust choice carries the directory token it was made from; a refused one reloads the folder now at the path', async subtest => {
    // The backend binds a tool trust or agent choice to the directory whose
    // settings the dialog showed. Here the folder is replaced outside the app
    // after the project opened: the first choice is refused (409), the dialog
    // keeps the error and shows the current folder's settings, and only a
    // choice made again, with the new token, is accepted.
    const page = await browser.newPage({ viewport: { width: 1400, height: 900 } })
    subtest.after(async () => { if (!page.isClosed()) await page.close() })
    const errors: string[] = []
    page.on('pageerror', (error: Error) => errors.push(error.message))
    await page.addInitScript(() => localStorage.setItem('no-code-frontend-builder-tour-completed', 'true'))
    let token = 'token-a'
    let stored = { ...DEFAULT_SETTINGS }
    const puts: Record<string, unknown>[] = []
    const refusal = 'Could not confirm that the project folder is still the one whose settings were loaded, so the tool trust and agent were not changed. Reopen the settings and choose them again.'
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown, status = 200) => route.fulfill({ json: body, status, headers: cors })
      if (route.request().method() === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path === '/api/projects/shop/settings' && route.request().method() === 'PUT') {
        const body = route.request().postDataJSON() as Record<string, unknown>
        puts.push(body)
        if (puts.length === 1) {
          token = 'token-b'  // the folder was replaced before this save
          await json({ error: refusal }, 409)
        } else if (body.directory_token !== token) await json({ error: refusal }, 409)
        else {
          const patch = { ...body }
          delete patch.directory_token
          stored = { ...stored, ...patch }
          await json({ settings: stored, directory_token: token })
        }
      } else if (path === '/api/projects/shop/settings') await json({ settings: stored, directory_token: token })
      else if (path.endsWith('/settings')) await json({ settings: DEFAULT_SETTINGS, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path === '/api/projects') await json([{ id: 'shop', name: 'shop' }])
      else if (path.endsWith('/start')) await json({ url: 'http://localhost:3300/shop' })
      else if (path.endsWith('/history')) await json({ versions: [], current_version: null })
      else if (path.endsWith('/auth-status')) await json({ installed: true, logged_in: true })
      else await json({ agents: [], starters: [], design_systems: [], routes: [], references: [], models: [], manualCount: 0, components: [], screenshots: [] })
    })
    await page.route('http://localhost:330*/**', (route: Route) => route.fulfill({
      contentType: 'text/html', body: '<!doctype html><html><body><h1>Preview fixture</h1></body></html>',
    }))
    await page.goto(url)
    await page.getByRole('button', { name: 'I Understand and Accept' }).click()
    await page.getByRole('button', { name: /^Projects/ }).click()
    await page.getByRole('button', { name: 'shop', exact: true }).click()
    await page.locator('iframe[title="Preview"]').waitFor()

    const chooseAllTools = async (dialog: ReturnType<typeof page.getByRole>) => {
      await dialog.getByText('All tools (experimental)').click()
      const confirm = page.getByRole('dialog', { name: 'Turn on All tools (experimental)?' })
      await confirm.waitFor()
      await confirm.getByRole('button', { name: 'Turn on' }).click()
      await confirm.waitFor({ state: 'detached' })
    }
    const allTools = (dialog: ReturnType<typeof page.getByRole>) =>
      dialog.getByRole('radio', { name: /All tools \(experimental\)/ })

    await page.getByRole('button', { name: 'Project settings' }).click()
    const settings = page.getByRole('dialog', { name: /^Project settings/ })
    await settings.waitFor()
    await chooseAllTools(settings)
    await settings.getByRole('button', { name: /^Save/ }).click()
    await settings.getByText(refusal).waitFor()
    // Still open, the error kept, and the choice cleared: the dialog now
    // shows the folder at the path, which has not been granted anything.
    const filesAndShell = settings.getByRole('radio', { name: /Files and shell only/ })
    for (let i = 0; i < 50 && !(await filesAndShell.isChecked()); i++) await page.waitForTimeout(20)
    assert.equal(await filesAndShell.isChecked(), true)
    assert.equal(await allTools(settings).isChecked(), false)
    assert.ok(await settings.getByText(refusal).isVisible())

    await chooseAllTools(settings)
    await settings.getByRole('button', { name: /^Save/ }).click()
    await settings.waitFor({ state: 'detached' })

    assert.deepEqual(puts, [
      { tool_trust: 'all_tools', directory_token: 'token-a' },
      { tool_trust: 'all_tools', directory_token: 'token-b' },
    ], 'each choice carries the token of the read the dialog showed')
    assert.equal(stored.tool_trust, 'all_tools')
    assert.deepEqual(errors, [])
    await page.close()
  })

  await t.test('review: the saved review shows at once; a run shows elapsed time, can be cancelled, and saves', async subtest => {
    // A review is a full Kiro run (~2-5 min). Before this the tab sat on
    // "This may take a minute" with no sign of life, no way out, and threw
    // the result away, so every visit started another multi-minute run.
    const page = await browser.newPage({ viewport: { width: 1400, height: 900 } })
    subtest.after(async () => { if (!page.isClosed()) await page.close() })
    const errors: string[] = []
    page.on('pageerror', (error: Error) => errors.push(error.message))
    await page.addInitScript(() => localStorage.setItem('no-code-frontend-builder-tour-completed', 'true'))
    const saved = { findings: [{ ...finding, title: 'Saved finding' }], created_at: new Date(Date.now() - 5 * 60_000).toISOString() }
    let posts = 0
    let held: Route | null = null
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown) => route.fulfill({ json: body, headers: cors })
      if (route.request().method() === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path.endsWith('/design-critique') && route.request().method() === 'GET') await json(saved)
      else if (path.endsWith('/design-critique')) { posts++; held = route }
      else if (path === '/api/projects') await json([{ id: 'shop', name: 'shop' }])
      else if (path.endsWith('/settings')) await json({ settings: DEFAULT_SETTINGS, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path.endsWith('/start')) await json({ url: 'http://localhost:3300/shop' })
      else if (path.endsWith('/history')) await json({ versions: [], current_version: null })
      else if (path.endsWith('/auth-status')) await json({ installed: true, logged_in: true })
      else await json({ agents: [], starters: [], design_systems: [], routes: [], references: [], models: [], manualCount: 0 })
    })
    await page.route('http://localhost:330*/**', (route: Route) => route.fulfill({ contentType: 'text/html', body: '<h1>Preview</h1>' }))
    await page.goto(url)
    await page.getByRole('button', { name: 'I Understand and Accept' }).click()
    await page.getByRole('button', { name: /^Projects/ }).click()
    await page.getByRole('button', { name: 'shop', exact: true }).click()
    await page.locator('iframe[title="Preview"]').waitFor()

    // (1) Opening Review shows the saved review without starting a run.
    await page.getByRole('button', { name: /^Review/ }).click()
    await page.getByText('Saved finding', { exact: true }).waitFor()
    await page.getByText(/Reviewed 5 min ago/).waitFor()
    assert.equal(posts, 0)

    // (2) Re-analyze: a live elapsed timer and a Cancel button; cancelling
    //     restores the previous review and stops nothing else.
    await page.getByRole('button', { name: 'Re-analyze' }).click()
    await page.getByText(/Reviewing the design/).waitFor()
    await page.waitForFunction(() => /\b0:0[1-9]\b/.test(document.body.innerText))
    assert.equal(posts, 1)
    await page.getByRole('button', { name: 'Cancel review' }).click()
    await page.getByText('Saved finding', { exact: true }).waitFor()
    await page.getByText(/Review cancelled/).waitFor()

    // (3) A run that completes replaces the review and stamps it.
    await page.getByRole('button', { name: 'Re-analyze' }).click()
    await page.waitForFunction(() => document.body.innerText.includes('Reviewing the design'))
    await page.waitForTimeout(100)
    const progress = [{ status: 'analyzing' }, { status: 'progress', activity: 'Reading src/App.tsx' }, { status: 'complete', findings: [{ ...finding, title: 'Fresh finding' }], created_at: new Date().toISOString() }]
    await held!.fulfill({ body: progress.map(e => `data: ${JSON.stringify(e)}\n\n`).join(''), contentType: 'text/event-stream', headers: cors })
    await page.getByText('Fresh finding', { exact: true }).waitFor()
    await page.getByText(/Reviewed just now/).waitFor()
    assert.equal(await page.getByText('Saved finding', { exact: true }).count(), 0)

    // (4) A failed run says so in the tab, keeps the last review, and offers a retry.
    await page.getByRole('button', { name: 'Re-analyze' }).click()
    await page.waitForFunction(() => document.body.innerText.includes('Reviewing the design'))
    await page.waitForTimeout(100)
    await held!.fulfill({ body: `data: ${JSON.stringify({ error: 'Could not parse critique results.' })}\n\n`, contentType: 'text/event-stream', headers: cors })
    await page.getByText(/Could not parse critique results/).first().waitFor()
    await page.getByText('Fresh finding', { exact: true }).waitFor()
    assert.deepEqual(errors, [])
    await page.close()
  })

  await t.test('contrast gate: axe reports no color-contrast violations in the builder chrome, in either theme', async subtest => {
    // The builder shows its users an A11y score for their apps; its own
    // chrome must pass the same bar. This runs axe against the builder
    // document (not the preview) on the home screen and the open-project
    // view in both themes. It is the gate that stops a half-themed light mode.
    const { readFileSync } = await import('node:fs')
    const axeSource = readFileSync(new URL('../node_modules/axe-core/axe.min.js', import.meta.url), 'utf8')
    const page = await browser.newPage({ viewport: { width: 1400, height: 900 } })
    subtest.after(async () => { if (!page.isClosed()) await page.close() })
    const errors: string[] = []
    page.on('pageerror', (error: Error) => errors.push(error.message))
    const moduleFailures: string[] = []
    page.on('requestfailed', (request: { resourceType(): string; url(): string; failure(): { errorText: string } | null }) => {
      if (request.resourceType() === 'script') moduleFailures.push(`${request.url()}: ${request.failure()?.errorText}`)
    })
    page.on('response', (response: { status(): number; url(): string; request(): { resourceType(): string } }) => {
      if (response.request().resourceType() === 'script' && response.status() >= 400) {
        moduleFailures.push(`${response.url()}: HTTP ${response.status()}`)
      }
    })
    await page.addInitScript(() => localStorage.setItem('no-code-frontend-builder-tour-completed', 'true'))
    const codeSource = 'export const App = () => <h1>Hi</h1>\n'
    const versions = [1, 2].map(v => ({ timestamp: `s${v}`, version: v, kind: 'edit', message: 'Saved', created_at: '2026-01-01T00:00:00Z', files_modified: [], summary: null, rewind_of: null, is_current: v === 2 }))
    await page.route('http://127.0.0.1:5050/api/**', async (route: Route) => {
      const path = new URL(route.request().url()).pathname
      const json = (body: unknown) => route.fulfill({ json: body, headers: cors })
      if (route.request().method() === 'OPTIONS') {
        await route.fulfill({ headers: { ...cors, 'access-control-allow-methods': '*', 'access-control-allow-headers': '*' }, body: '' })
      } else if (path === '/api/projects') await json([{ id: 'shop', name: 'shop' }])
      else if (path.endsWith('/settings')) await json({ settings: DEFAULT_SETTINGS, options: DEFAULT_SETTINGS_OPTIONS })
      else if (path.endsWith('/start')) await json({ url: 'http://localhost:3300/shop' })
      else if (path.endsWith('/history')) await json({ versions, current_version: 2 })
      else if (path.endsWith('/auth-status')) await json({ installed: true, logged_in: true })
      else if (path.endsWith('/design-critique') && route.request().method() === 'GET') await route.fulfill({ status: 404, json: {}, headers: cors })
      else if (path.endsWith('/design-critique')) await route.fulfill({ body: sse('Contrast finding'), contentType: 'text/event-stream', headers: cors })
      else if (path.endsWith('/navigation-map')) await json({ routes: [{ path: '/', component: 'Home', label: 'Home' }, { path: '/about', component: 'About', label: 'About' }], edges: [{ from: '/', to: '/about', label: 'About' }], unresolved: 0, thumbnails: {} })
      else if (path.endsWith('/files')) await json({ tree: [{ name: 'src', path: 'src', type: 'dir', children: [{ name: 'App.tsx', path: 'src/App.tsx', type: 'file', size: 40 }] }] })
      else if (path.endsWith('/files/src/App.tsx')) await json({ path: 'src/App.tsx', language: 'tsx', content: codeSource, size: 40 })
      else await json({ agents: [], starters: [], design_systems: [], routes: [], references: [], models: [], manualCount: 0, components: [], screenshots: [] })
    })
    await page.route('http://localhost:330*/**', (route: Route) => route.fulfill({ contentType: 'text/html', body: '<h1>Preview fixture</h1>' }))

    type Violation = { id: string; nodes: { target: string[]; failureSummary: string }[] }
    const contrastViolations = async (label: string) => {
      await page.evaluate(axeSource)
      const result = await page.evaluate(async () => {
        const axe = (window as unknown as { axe: { run: (ctx: unknown, opts: unknown) => Promise<{ violations: Violation[] }> } }).axe
        // The preview iframe is the user's app, scored elsewhere; exclude it.
        return axe.run({ exclude: [['iframe']] }, { runOnly: ['color-contrast'] })
      })
      return (result.violations as Violation[]).flatMap((v: Violation) => v.nodes.map((n: Violation["nodes"][number]) => `${label}: ${n.target.join(' ')} — ${n.failureSummary.split('\n')[1] ?? ''}`))
    }

    const failures: string[] = []
    for (const scheme of ['light', 'dark'] as const) {
      await page.emulateMedia({ colorScheme: scheme })
      await page.goto(url)
      await page.getByRole('button', { name: 'I Understand and Accept' }).click()
      await page.waitForFunction((s: string) => document.documentElement.classList.contains(s), scheme)
      // Scan only once the disclaimer has fully gone: mid-fade, its text sits
      // on a half-transparent scrim and axe measures a colour nobody sees.
      await page.getByText('Security Notice', { exact: true }).waitFor({ state: 'detached' })
      failures.push(...await contrastViolations(`${scheme} home`))
      await page.getByRole('button', { name: /^Projects/ }).click()
      await page.getByRole('button', { name: 'shop', exact: true }).click()
      await page.locator('iframe[title="Preview"]').waitFor()
      await page.getByRole('button', { name: /^Review/ }).click()
      await page.getByText('Contrast finding', { exact: true }).waitFor()
      failures.push(...await contrastViolations(`${scheme} builder+review`))
      await page.getByTitle('Preview, compare, or rewind to an earlier version').click()
      await page.getByTitle('Preview v1 without changing the project').waitFor()
      failures.push(...await contrastViolations(`${scheme} versions`))
      // Tools > Code: the explorer and the highlighted source both sit on the
      // panel's own background, which must follow the builder theme.
      await page.getByTitle('Pages, components, and data').click()
      await page.getByRole('button', { name: /^Code/ }).click()
      // src is expanded by default.
      const fileResponse = page.waitForResponse((response: { url(): string }) =>
        new URL(response.url()).pathname === '/api/projects/shop/files/src/App.tsx')
      await page.getByRole('button', { name: 'App.tsx', exact: true }).click()
      const codeViewer = page.getByRole('region', { name: 'Code viewer', exact: true })
      try {
        const response = await fileResponse
        assert.equal(response.status(), 200)
        assert.equal((await response.json()).content, codeSource)
        // The first open loads the real Shiki grammars as well as the file.
        // Give that cold load its own budget before measuring token contrast.
        const lines = codeViewer.locator('pre.shiki .line')
        await lines.first().waitFor({ timeout: 60_000 })
        const rendered = await lines.evaluateAll((elements: Element[]) => elements.map(line =>
          Array.from(line.children).filter(token => !token.classList.contains('ncfb-ln'))
            .map(token => token.textContent).join('')).join('\n'))
        assert.equal(rendered, codeSource)
        const keywordColor = await lines.first().evaluate((line: Element) =>
          Array.from(line.children).find(token => token.textContent?.startsWith('export'))?.getAttribute('style'))
        assert.match(keywordColor ?? '', /color:/, `${scheme}: source has a highlighted keyword`)
      } catch (error) {
        subtest.diagnostic(JSON.stringify({
          scheme, url: page.url(), moduleFailures, errors,
          codeViewer: await codeViewer.textContent({ timeout: 1_000 }).catch(() => null),
        }))
        throw error
      }
      failures.push(...await contrastViolations(`${scheme} code`))
      // The panel stays inside the preview area: it used to be sized to the
      // window, so its right side ran under the chat column.
      const inPreview = async (name: string) => {
        const box = await page.getByRole('region', { name, exact: true }).boundingBox()
        const area = await page.locator('[data-panel-bounds]').boundingBox()
        assert.ok(box && area, `${name} and preview area are laid out`)
        assert.ok(box.x >= area.x && box.x + box.width <= area.x + area.width + 0.5,
          `${name} [${box.x}, ${box.x + box.width}] fits the preview area [${area.x}, ${area.x + area.width}]`)
      }
      await inPreview('Code viewer')
      // Tools > Pages: the flow canvas follows the builder theme (it was
      // hardcoded dark).
      await page.getByRole('button', { name: 'Close code viewer', exact: true }).click()
      await page.getByTitle('Pages, components, and data').click()
      await page.getByRole('button', { name: /^Pages/ }).click()
      await page.locator('.react-flow').waitFor()
      assert.equal(await page.locator('.react-flow').evaluate((el: Element, s: string) => el.classList.contains(s), scheme), true, `flow canvas in ${scheme}`)
      await inPreview('Page map')
      failures.push(...await contrastViolations(`${scheme} pages`))
    }
    assert.deepEqual(failures, [], `color-contrast violations:\n${failures.join('\n')}`)
    assert.deepEqual(errors, [])
    await page.close()
  })
})
