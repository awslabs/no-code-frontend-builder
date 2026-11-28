// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { unzipSync } from 'fflate'
import {
  base64ToBytes, bytesToBase64, pngSize, fitInBox, notesForRoute,
  capturableRoutes, capturePath, captureTargets, remapCaptureResults, safeFilename, composeSlides, buildDeckPptx, buildDeckHtml,
  type DeckOptions, type DeckRoute,
} from '../src/lib/deck.ts'

/** Minimal valid PNG header (signature + IHDR) declaring the given size. */
function pngBytes(w: number, h: number): Uint8Array {
  const bytes = new Uint8Array(33)
  bytes.set([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])
  const dv = new DataView(bytes.buffer)
  dv.setUint32(8, 13) // IHDR length
  bytes.set([0x49, 0x48, 0x44, 0x52], 12) // "IHDR"
  dv.setUint32(16, w)
  dv.setUint32(20, h)
  return bytes
}

const baseOpts = (over: Partial<DeckOptions> = {}): DeckOptions => ({
  projectName: 'My App',
  description: 'A demo',
  version: 3,
  accent: '#8b5cf6',
  theme: 'light',
  includeFlow: false,
  includeNotes: true,
  versions: [],
  date: new Date('2026-01-15T12:00:00Z'),
  ...over,
})

const okRoute = (route: string, label = route): DeckRoute =>
  ({ route, label, component: null, png: bytesToBase64(pngBytes(160, 90)), error: null })

const slideTexts = (s: { texts?: { runs: { text: string }[] }[] }) =>
  (s.texts ?? []).flatMap(t => t.runs.map(r => r.text))

// ---------------------------------------------------------------------------
// capturableRoutes
// ---------------------------------------------------------------------------

test('capturableRoutes keeps concrete routes, the catch-all, and drops parameterised ones', () => {
  const routes = [
    { path: '/' },
    { path: '/orders' },
    { path: '/orders/:id' },
    { path: '/files/*' },
    { path: '/*' },
    { path: 'about' },
    { path: '/users/:userId/posts' },
    { path: '/gone', redirect: true },
  ]
  // The catch-all renders a real page (the 404) so it is capturable. The
  // route parser emits it as '/*' — WITH the leading slash — which is the
  // shape that matters here; an earlier fix only accepted a bare '*' and so
  // never fired against real projects. A prefix splat like '/files/*' still
  // needs a sub-path to mean anything, ':id' routes need data, and a redirect
  // has no screen, so all of those stay out.
  assert.deepEqual(capturableRoutes(routes).map(r => r.path), ['/', '/orders', '/*'])
  // A router-style bare '*' is accepted too, for callers that normalise differently.
  assert.deepEqual(capturableRoutes([{ path: '*' }]).map(r => r.path), ['*'])
})

test('capturableRoutes keeps a parameterised route when the backend supplied a sample path', () => {
  const routes = [
    { path: '/patients', sample: null },
    { path: '/patients/:patientId', sample: '/patients/pt-001' },
    { path: '/watch/:videoId', sample: null },
  ]
  assert.deepEqual(capturableRoutes(routes).map(r => r.path), ['/patients', '/patients/:patientId'])
})

test('captureTargets pairs each route with the URL to visit; results map back to the route', () => {
  const routes = [
    { path: '/', sample: null },
    { path: '/patients/:patientId', sample: '/patients/pt-001' },
    { path: '/*', sample: null },
  ]
  const targets = captureTargets(routes)
  assert.deepEqual(targets, [
    { route: '/', visit: '/' },
    { route: '/patients/:patientId', visit: '/patients/pt-001' },
    { route: '/*', visit: '/*' },
  ])
  // The bridge reports results by the path it visited. The thumbnail index and
  // the flow map are keyed by the route's own path, so results are re-keyed.
  const results = [
    { route: '/patients/pt-001', png: 'AAA', error: null, errors: [] },
    { route: '/*', png: 'BBB', error: null, errors: [] },
    { route: '/', png: null, error: 'boom', errors: [] },
  ]
  assert.deepEqual(remapCaptureResults(results, targets).map(r => [r.route, r.png]), [
    ['/patients/:patientId', 'AAA'], ['/*', 'BBB'], ['/', null],
  ])
})

test('capturePath makes the catch-all visitable and leaves concrete routes alone', () => {
  // Both capture validators (desktop security-utils CAPTURE_ROUTE_RE and the
  // backend screenshot_service _ROUTE_RE) require a leading slash, so a bare
  // '*' would be rejected before it ever reached a browser.
  assert.equal(capturePath('*'), '/*')
  assert.equal(capturePath('/*'), '/*')
  assert.equal(capturePath('/'), '/')
  assert.equal(capturePath('/orders'), '/orders')
})

test('capturePath output satisfies the leading-slash contract for every capturable route', () => {
  const routes = [{ path: '/' }, { path: '/orders' }, { path: '*' }]
  for (const r of capturableRoutes(routes)) {
    const p = capturePath(r.path)
    assert.ok(p.startsWith('/'), `${r.path} -> ${p} must start with /`)
    assert.ok(!p.includes('//'), `${r.path} -> ${p} must not contain //`)
  }
})

test('capturableRoutes preserves order and extra properties', () => {
  const routes = [
    { path: '/b', label: 'B' },
    { path: '/a', label: 'A' },
  ]
  assert.deepEqual(capturableRoutes(routes), routes)
})

test('capturableRoutes drops routes that render a redirect', () => {
  // A catch-all whose element is <Navigate> has no screen of its own: visiting
  // it bounces elsewhere, so capturing it yields a duplicate of the target.
  const routes = [
    { path: '/', redirect: false },
    { path: '/old', redirect: true },
    { path: '*', redirect: true },
  ]
  assert.deepEqual(capturableRoutes(routes).map(r => r.path), ['/'])
})

test('capturableRoutes keeps a catch-all that renders a real page', () => {
  // <Route path="*" element={<NotFound />} /> is a genuine screen.
  const routes = [{ path: '/', redirect: false }, { path: '*', redirect: false }]
  assert.deepEqual(capturableRoutes(routes).map(r => r.path), ['/', '*'])
})

test('capturableRoutes treats a missing redirect flag as not a redirect', () => {
  // Older callers pass routes without the field; they must not vanish.
  assert.deepEqual(capturableRoutes([{ path: '/' }, { path: '*' }]).map(r => r.path), ['/', '*'])
})

test('capturableRoutes of an empty list is empty', () => {
  assert.deepEqual(capturableRoutes([]), [])
})

// ---------------------------------------------------------------------------
// safeFilename
// ---------------------------------------------------------------------------

test('safeFilename neutralises path separators and traversal sequences', () => {
  for (const hostile of ['../../etc/passwd', '..\\..\\win', 'a/b/c', 'a\\b', '/absolute/path']) {
    for (const ext of ['pptx', 'pdf'] as const) {
      const name = safeFilename(hostile, 1, ext)
      assert.ok(!name.includes('/'), `${JSON.stringify(hostile)} -> ${name} contains /`)
      assert.ok(!name.includes('\\'), `${JSON.stringify(hostile)} -> ${name} contains \\`)
      assert.ok(name.endsWith(`.${ext}`))
    }
  }
})

test('safeFilename never yields an empty or dot-only filename', () => {
  for (const degenerate of ['', '   ']) {
    assert.equal(safeFilename(degenerate, null, 'pptx'), 'prototype.pptx')
  }
  // Even for pathological input, the stem before the extension is non-empty,
  // contains no separators, and the result is never "." or "..".
  // (Control whitespace like "\t\n" is dash-replaced rather than trimmed, so it
  // yields "--.<ext>" — odd-looking but harmless and non-empty.)
  for (const weird of ['\t\n', '..', '.', '...', '<>:|?*']) {
    const name = safeFilename(weird, null, 'pdf')
    assert.ok(name.endsWith('.pdf'))
    assert.ok(name.length > '.pdf'.length, `${JSON.stringify(weird)} -> ${name} has an empty stem`)
    assert.ok(!/[/\\]/.test(name))
    assert.notEqual(name, '.')
    assert.notEqual(name, '..')
  }
})

test('safeFilename replaces unicode and shell metacharacters, collapses whitespace', () => {
  const name = safeFilename('café  ☕  $(rm -rf)', null, 'pptx')
  assert.ok(/^[A-Za-z0-9._ -]+\.pptx$/.test(name), `unexpected characters in ${name}`)
  assert.ok(!name.includes('  '), 'runs of whitespace must collapse')
  assert.ok(!name.includes('$('))
})

test('safeFilename caps very long names at 80 characters of stem', () => {
  const name = safeFilename('x'.repeat(300), 12, 'pptx')
  assert.equal(name, `${'x'.repeat(80)}-v12.pptx`)
})

test('safeFilename appends the version only when one is given', () => {
  assert.equal(safeFilename('Report', 7, 'pdf'), 'Report-v7.pdf')
  assert.equal(safeFilename('Report', null, 'pdf'), 'Report.pdf')
  assert.equal(safeFilename('Report', 0, 'pdf'), 'Report-v0.pdf')
})

// ---------------------------------------------------------------------------
// base64 helpers and pngSize
// ---------------------------------------------------------------------------

test('base64 helpers round-trip all byte values and large buffers', () => {
  const all = new Uint8Array(256).map((_v, i) => i)
  assert.deepEqual(base64ToBytes(bytesToBase64(all)), all)
  // Larger than the 0x8000 encoding chunk, so the chunked path is exercised.
  const big = new Uint8Array(0x8000 * 2 + 17).map((_v, i) => (i * 31) & 0xff)
  assert.deepEqual(base64ToBytes(bytesToBase64(big)), big)
})

test('pngSize reads the IHDR dimensions', () => {
  assert.deepEqual(pngSize(pngBytes(1280, 720)), { w: 1280, h: 720 })
})

test('pngSize honours a subarray byteOffset', () => {
  const png = pngBytes(64, 32)
  const padded = new Uint8Array(png.length + 5)
  padded.set([1, 2, 3, 4, 5])
  padded.set(png, 5)
  assert.deepEqual(pngSize(padded.subarray(5)), { w: 64, h: 32 })
})

test('pngSize rejects short buffers and non-PNG data', () => {
  assert.equal(pngSize(new Uint8Array(10)), null)
  const notPng = pngBytes(4, 4)
  notPng[0] = 0x00
  assert.equal(pngSize(notPng), null)
})

// ---------------------------------------------------------------------------
// fitInBox
// ---------------------------------------------------------------------------

test('fitInBox preserves aspect ratio, fits inside the box, and centers', () => {
  const box = { x: 1, y: 2, w: 8, h: 6 }
  for (const pic of [{ w: 16, h: 9 }, { w: 9, h: 16 }, { w: 4, h: 3 }]) {
    const fit = fitInBox(pic, box)
    assert.ok(Math.abs(fit.w / fit.h - pic.w / pic.h) < 1e-9, 'aspect ratio must be preserved')
    assert.ok(fit.w <= box.w + 1e-9 && fit.h <= box.h + 1e-9, 'must fit inside the box')
    assert.ok(fit.w === box.w || fit.h === box.h, 'must touch the box on the limiting axis')
    assert.ok(Math.abs((fit.x - box.x) - (box.x + box.w - fit.x - fit.w)) < 1e-9, 'horizontally centered')
    assert.ok(Math.abs((fit.y - box.y) - (box.y + box.h - fit.y - fit.h)) < 1e-9, 'vertically centered')
  }
})

test('fitInBox fills a box with the exact same aspect ratio', () => {
  const fit = fitInBox({ w: 160, h: 90 }, { x: 0, y: 0, w: 16, h: 9 })
  assert.deepEqual(fit, { x: 0, y: 0, w: 16, h: 9 })
})

// ---------------------------------------------------------------------------
// notesForRoute
// ---------------------------------------------------------------------------

test('notesForRoute matches versions by component name, case-insensitively', () => {
  const route: DeckRoute = { route: '/orders', label: 'Orders', component: 'OrdersPage', png: null, error: null }
  const versions = [
    { version: 1, message: 'initial build', files_modified: ['src/pages/ordersPAGE.tsx'] },
    { version: 2, message: 'style tweak', files_modified: ['src/pages/Home.tsx'] },
    { version: 3, message: 'no file list' },
    { version: 4, message: 'orders fix', files_modified: ['src/OrdersPage.tsx', 'src/other.ts'] },
  ]
  assert.deepEqual(notesForRoute(route, versions), ['v1 · initial build', 'v4 · orders fix'])
})

test('notesForRoute is empty for a route without a component', () => {
  const route: DeckRoute = { route: '/x', label: 'X', component: null, png: null, error: null }
  assert.deepEqual(notesForRoute(route, [{ version: 1, message: 'm', files_modified: ['anything'] }]), [])
})

// ---------------------------------------------------------------------------
// composeSlides
// ---------------------------------------------------------------------------

test('zero captures produce exactly a title and a closing slide', () => {
  const slides = composeSlides(baseOpts(), [])
  assert.equal(slides.length, 2)
  assert.ok(slideTexts(slides[0]).includes('My App'), 'title slide names the project')
  assert.ok(slideTexts(slides[1]).some(t => t.includes('Built with No-Code Frontend Builder')))
})

test('an empty project name falls back to "Prototype" on the title slide', () => {
  const slides = composeSlides(baseOpts({ projectName: '' }), [])
  assert.ok(slideTexts(slides[0]).includes('Prototype'))
})

test('one slide per route, in order, between title and closing', () => {
  const routes = [okRoute('/', 'Home'), okRoute('/about', 'About'), okRoute('/contact', 'Contact')]
  const slides = composeSlides(baseOpts(), routes)
  assert.equal(slides.length, 5)
  assert.ok(slideTexts(slides[1]).includes('Home'))
  assert.ok(slideTexts(slides[2]).includes('About'))
  assert.ok(slideTexts(slides[3]).includes('Contact'))
  // Each route slide carries its path in the footer.
  assert.ok(slideTexts(slides[2]).includes('/about'))
})

test('a successful capture becomes a fitted picture on the slide', () => {
  const slides = composeSlides(baseOpts(), [okRoute('/wide')])
  const pics = slides[1].pictures ?? []
  assert.equal(pics.length, 1)
  assert.deepEqual(pngSize(pics[0].png), { w: 160, h: 90 }, 'the decoded capture bytes are embedded')
  assert.ok(Math.abs(pics[0].w / pics[0].h - 160 / 90) < 1e-9, 'picture placed with its own aspect ratio')
})

test('a failed capture renders a placeholder frame and the error text instead of a picture', () => {
  const failed: DeckRoute = { route: '/broken', label: 'Broken', component: null, png: null, error: 'timed out' }
  const slides = composeSlides(baseOpts(), [failed])
  assert.equal(slides[1].pictures, undefined)
  assert.ok((slides[1].rects ?? []).length >= 1, 'placeholder frame rect expected')
  assert.ok(slideTexts(slides[1]).includes('timed out'))
})

test('a failed capture without a message uses the default explanation', () => {
  const failed: DeckRoute = { route: '/broken', label: 'Broken', component: null, png: null, error: null }
  const slides = composeSlides(baseOpts(), [failed])
  assert.ok(slideTexts(slides[1]).includes('Page did not load'))
})

test('the flow slide appears only with includeFlow, a flow PNG, and more than one route', () => {
  const flowPng = bytesToBase64(pngBytes(800, 400))
  const two = [okRoute('/'), okRoute('/a')]
  const withFlow = composeSlides(baseOpts({ includeFlow: true, flowPng }), two)
  assert.equal(withFlow.length, 5, 'title + flow + 2 routes + closing')
  assert.ok(slideTexts(withFlow[1]).includes('Screen flow'))
  assert.equal((withFlow[1].pictures ?? []).length, 1)

  // Missing any of the three conditions drops the flow slide (title + routes + closing only).
  assert.equal(composeSlides(baseOpts({ includeFlow: false, flowPng }), two).length, 4)
  assert.equal(composeSlides(baseOpts({ includeFlow: true, flowPng: null }), two).length, 4)
  assert.equal(composeSlides(baseOpts({ includeFlow: true, flowPng }), [okRoute('/')]).length, 3)
})

test('speaker notes carry the route, version, and matching transcript entries', () => {
  const route: DeckRoute = { ...okRoute('/orders', 'Orders'), component: 'OrdersPage' }
  const versions = [{ version: 2, message: 'orders polish', files_modified: ['src/OrdersPage.tsx'] }]
  const slides = composeSlides(baseOpts({ versions, version: 9 }), [route])
  const notes = slides[1].notes
  assert.ok(notes, 'route slide must have notes when includeNotes is on')
  assert.ok(notes.includes('Route: /orders'))
  assert.ok(notes.includes('Version: v9'))
  assert.ok(notes.includes('v2 · orders polish'))
})

test('includeNotes: false suppresses notes on every slide', () => {
  const slides = composeSlides(baseOpts({ includeNotes: false }), [okRoute('/')])
  for (const s of slides) assert.equal(s.notes, undefined)
})

test('the version label appears on the title slide only when a version is set', () => {
  const withV = composeSlides(baseOpts({ version: 5 }), [])
  assert.ok(slideTexts(withV[0]).some(t => t.includes('v5')))
  const withoutV = composeSlides(baseOpts({ version: null }), [])
  assert.ok(!slideTexts(withoutV[0]).some(t => t.includes('v5')))
})

test('composeSlides is deterministic for a fixed date', () => {
  const routes = [okRoute('/'), okRoute('/a')]
  assert.deepEqual(
    composeSlides(baseOpts({ includeFlow: true, flowPng: bytesToBase64(pngBytes(8, 4)) }), routes),
    composeSlides(baseOpts({ includeFlow: true, flowPng: bytesToBase64(pngBytes(8, 4)) }), routes),
  )
})

// ---------------------------------------------------------------------------
// buildDeckHtml
// ---------------------------------------------------------------------------

test('HTML rendition has one page section per slide', () => {
  const routes = [okRoute('/'), okRoute('/a')]
  const opts = baseOpts()
  const html = buildDeckHtml(opts, routes)
  const pages = html.match(/<section class="page"/g) ?? []
  assert.equal(pages.length, composeSlides(opts, routes).length)
})

test('HTML rendition escapes untrusted project and route text', () => {
  const hostile = '<img src=x onerror=alert(1)> & "quotes"'
  const routes: DeckRoute[] = [{ route: '/x', label: `L ${hostile}`, component: null, png: null, error: `E ${hostile}` }]
  const html = buildDeckHtml(baseOpts({ projectName: `N ${hostile}`, description: `D ${hostile}` }), routes)
  assert.ok(!html.includes('<img src=x'), 'raw markup must not survive')
  assert.ok(html.includes('N &lt;img src=x onerror=alert(1)&gt; &amp; "quotes"'), 'title/name escaped')
  assert.ok(html.includes('L &lt;img'), 'route label escaped')
  assert.ok(html.includes('E &lt;img'), 'route error escaped')
  assert.ok(html.includes('D &lt;img'), 'description escaped')
})

test('HTML rendition embeds captures as PNG data URLs and sizes pages to the slide', () => {
  const html = buildDeckHtml(baseOpts(), [okRoute('/')])
  assert.ok(html.includes(`data:image/png;base64,${bytesToBase64(pngBytes(160, 90))}`))
  assert.ok(html.includes('@page { size: 13.333in 7.5in; margin: 0; }'))
})

// ---------------------------------------------------------------------------
// buildDeckPptx (integration with the PPTX writer)
// ---------------------------------------------------------------------------

test('buildDeckPptx produces a parseable ZIP whose slide count matches the composition', () => {
  const routes = [okRoute('/'), okRoute('/a')]
  const opts = baseOpts()
  const files = unzipSync(buildDeckPptx(opts, routes))
  const slideParts = Object.keys(files).filter(k => /^ppt\/slides\/slide\d+\.xml$/.test(k))
  assert.equal(slideParts.length, composeSlides(opts, routes).length)
})
