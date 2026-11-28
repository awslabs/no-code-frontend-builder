// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// The project's Documentation (ARCHITECTURE.md) appended to an exported deck.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { parseDocBlocks, docSlides, mermaidSources } from '../src/lib/deckDocs.ts'
import { composeSlides, buildDeckHtml, bytesToBase64, type DeckOptions } from '../src/lib/deck.ts'
import { SLIDE_W_IN, SLIDE_H_IN } from '../src/lib/pptx.ts'

const DOC = [
  '# Roastery Ops Architecture',
  '',
  '## Overview',
  '',
  'Roastery Ops is a **client-side** dashboard using `React` and [Cloudscape](https://cloudscape.design).',
  'It has no backend.',
  '',
  '## Component Diagram',
  '',
  '```mermaid',
  'graph TD',
  '    A[User] --> B[App]',
  '```',
  '',
  '## Key Components',
  '',
  '| Component | Responsibility |',
  '|---|---|',
  '| Shell | Top navigation |',
  '| Dashboard | Metrics |',
  '',
  '- First point',
  '- Second point',
  '1. Ordered one',
  '',
  '```ts',
  'const x = 1',
  '```',
].join('\n')

const baseOpts = (over: Partial<DeckOptions> = {}): DeckOptions => ({
  projectName: 'My App', description: 'A demo', version: 3, accent: '#8b5cf6', theme: 'light',
  includeFlow: false, includeNotes: false, versions: [], date: new Date('2026-01-15T12:00:00Z'), ...over,
})
const texts = (s: { texts?: { runs: { text: string }[] }[] }) => (s.texts ?? []).flatMap(t => t.runs.map(r => r.text))

test('parseDocBlocks recognises headings, paragraphs, tables, lists, code and mermaid, and strips inline markdown', () => {
  const blocks = parseDocBlocks(DOC)
  assert.deepEqual(blocks.map(b => b.kind), ['heading', 'heading', 'para', 'heading', 'diagram', 'heading', 'table', 'bullet', 'bullet', 'bullet', 'code'])
  assert.deepEqual(blocks[0], { kind: 'heading', level: 1, text: 'Roastery Ops Architecture' })
  // Consecutive lines join into one paragraph; **, ` and [text](url) become plain text.
  assert.deepEqual(blocks[2], { kind: 'para', text: 'Roastery Ops is a client-side dashboard using React and Cloudscape. It has no backend.' })
  assert.deepEqual(blocks[4], { kind: 'diagram', source: 'graph TD\n    A[User] --> B[App]' })
  assert.deepEqual(blocks[6], { kind: 'table', rows: [['Component', 'Responsibility'], ['Shell', 'Top navigation'], ['Dashboard', 'Metrics']] })
  assert.deepEqual(blocks[9], { kind: 'bullet', text: 'Ordered one', ordered: 1 })
  assert.deepEqual(blocks[10], { kind: 'code', text: 'const x = 1' })
  assert.deepEqual(mermaidSources(blocks), ['graph TD\n    A[User] --> B[App]'])
})

test('docSlides: a divider slide, then section slides; every text box stays on the slide', () => {
  const slides = docSlides(parseDocBlocks(DOC), { theme: 'light', accent: '#8b5cf6' })
  assert.ok(slides.length >= 3)
  assert.deepEqual(texts(slides[0]).slice(0, 2), ['Documentation', 'Roastery Ops Architecture'])
  const all = slides.flatMap(texts).join('\n')
  for (const needle of ['Overview', 'client-side dashboard', 'Key Components', 'Shell', 'Top navigation', 'First point', '1. Ordered one', 'const x = 1']) {
    assert.ok(all.includes(needle), `missing "${needle}"`)
  }
  for (const s of slides) {
    for (const t of s.texts ?? []) {
      assert.ok(t.x >= 0 && t.y >= 0 && t.x + t.w <= SLIDE_W_IN + 1e-9 && t.y + t.h <= SLIDE_H_IN + 1e-9, `text box off-slide: ${JSON.stringify({ ...t, runs: undefined })}`)
    }
  }
})

test('docSlides: a diagram with a rendered PNG becomes a picture; without one, a labelled placeholder', () => {
  const png = new Uint8Array(33); png.set([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]); new DataView(png.buffer).setUint32(16, 800); new DataView(png.buffer).setUint32(20, 400)
  const blocks = parseDocBlocks(DOC)
  const withPng = docSlides(blocks, { theme: 'light', accent: '#000', diagrams: new Map([['graph TD\n    A[User] --> B[App]', bytesToBase64(png)]]) })
  const diagramSlide = withPng.find(s => texts(s).includes('Component Diagram'))!
  assert.equal(diagramSlide.pictures?.length, 1)
  const pic = diagramSlide.pictures![0]
  assert.ok(Math.abs(pic.w / pic.h - 2) < 1e-6, 'aspect ratio kept')
  const without = docSlides(blocks, { theme: 'light', accent: '#000' })
  const placeholder = without.find(s => texts(s).includes('Component Diagram'))!
  assert.equal(placeholder.pictures, undefined)
  assert.ok(texts(placeholder).some(t => /Diagram not rendered/.test(t)))
})

test('docSlides paginates a long section across slides and marks the continuation', () => {
  const long = ['## Big Section', '', ...Array.from({ length: 60 }, (_, i) => `- Item number ${i + 1} with enough words to take a full line of text on the slide`)].join('\n')
  const slides = docSlides(parseDocBlocks(long), { theme: 'dark', accent: '#000' })
  const sections = slides.filter(s => texts(s).some(t => t.startsWith('Big Section')))
  assert.ok(sections.length >= 3, `expected pagination, got ${sections.length} slides`)
  assert.ok(texts(sections[1]).includes('Big Section (continued)'))
  const items = slides.flatMap(texts).filter(t => t.includes('Item number'))
  assert.equal(items.length, 60, 'no item lost or duplicated across page breaks')
})

test('composeSlides puts the documentation after the screens and before the closing slide; HTML (PDF) carries it too', () => {
  const docs = parseDocBlocks(DOC)
  const without = composeSlides(baseOpts(), [])
  const withDocs = composeSlides(baseOpts({ docs }), [])
  assert.ok(withDocs.length > without.length)
  assert.deepEqual(texts(withDocs[1]).slice(0, 1), ['Documentation'])
  assert.ok(texts(withDocs[withDocs.length - 1]).some(t => t.startsWith('Built with')))
  const html = buildDeckHtml(baseOpts({ docs }), [])
  assert.ok(html.includes('Key Components') && html.includes('Top navigation'))
})

test('an empty or missing document adds no slides', () => {
  assert.equal(composeSlides(baseOpts({ docs: parseDocBlocks('') }), []).length, composeSlides(baseOpts(), []).length)
  assert.equal(composeSlides(baseOpts({ docs: null }), []).length, 2)
})

test('the .pptx carries the documentation slides as real slide parts, code in a monospace face', async () => {
  const { unzipSync, strFromU8 } = await import('fflate')
  const { buildDeckPptx } = await import('../src/lib/deck.ts')
  const docs = parseDocBlocks(DOC)
  const files = unzipSync(buildDeckPptx(baseOpts({ docs }), []))
  const slideXml = Object.keys(files).filter(f => /^ppt\/slides\/slide\d+\.xml$/.test(f)).map(f => strFromU8(files[f])).join('\n')
  assert.equal(Object.keys(files).filter(f => /^ppt\/slides\/slide\d+\.xml$/.test(f)).length, composeSlides(baseOpts({ docs }), []).length)
  for (const needle of ['Documentation', 'Key Components', 'Top navigation', 'const x = 1']) assert.ok(slideXml.includes(needle), `pptx lacks "${needle}"`)
  assert.ok(slideXml.includes('typeface="Courier New"'))
})
