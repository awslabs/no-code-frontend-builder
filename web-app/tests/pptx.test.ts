// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { unzipSync, strFromU8 } from 'fflate'
import { buildPptx, SLIDE_W_IN, SLIDE_H_IN, type Deck, type Slide } from '../src/lib/pptx.ts'

const unzip = (deck: Deck) => {
  const files = unzipSync(buildPptx(deck))
  const text = (name: string) => {
    assert.ok(files[name], `missing zip entry ${name}`)
    return strFromU8(files[name])
  }
  return { files, text }
}

const PNG = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 1, 2, 3, 4])
const PNG2 = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 9, 8, 7])

const textSlide = (t: string): Slide => ({ texts: [{ x: 1, y: 1, w: 5, h: 1, runs: [{ text: t }] }] })

/**
 * Minimal XML well-formedness check: balanced tags, no raw "<" and no
 * non-entity "&" in text content. The writer never emits comments, CDATA,
 * or ">" inside attribute values, so "<[^>]*>" tokenisation is sound.
 */
function assertWellFormedXml(xml: string, label: string) {
  const tokens = xml.match(/<[^>]*>/g) ?? []
  assert.ok(tokens.length > 0, `${label}: expected tags`)
  const stack: string[] = []
  for (const tok of tokens) {
    if (tok.startsWith('<?')) continue
    if (tok.startsWith('</')) {
      const name = tok.slice(2, -1).trim()
      assert.equal(stack.pop(), name, `${label}: mismatched closing tag ${name}`)
    } else if (!tok.endsWith('/>')) {
      const m = tok.slice(1).match(/^[^\s/>]+/)
      assert.ok(m, `${label}: unparseable tag ${tok}`)
      stack.push(m[0])
    }
  }
  assert.deepEqual(stack, [], `${label}: unclosed tags remain`)
  const textOnly = xml.replace(/<[^>]*>/g, '')
  assert.ok(!textOnly.includes('<'), `${label}: raw < in text content`)
  assert.ok(!/&(?!amp;|lt;|gt;|quot;|apos;|#)/.test(textOnly), `${label}: unescaped & in text content`)
}

/** Resolve a rels target ("../media/image1.png") against the part owning the .rels file. */
function resolveRelTarget(relsPath: string, target: string): string {
  // ppt/slides/_rels/slide1.xml.rels -> base dir ppt/slides
  const baseDir = relsPath.split('/').slice(0, -2)
  const segments = [...baseDir]
  for (const seg of target.split('/')) {
    if (seg === '..') segments.pop()
    else if (seg !== '.') segments.push(seg)
  }
  return segments.join('/')
}

// ---------------------------------------------------------------------------
// Package structure
// ---------------------------------------------------------------------------

test('a deck produces all required OOXML parts and the zip parses', () => {
  const { files } = unzip({ title: 'T', slides: [textSlide('one'), textSlide('two')] })
  for (const required of [
    '[Content_Types].xml',
    '_rels/.rels',
    'ppt/presentation.xml',
    'ppt/_rels/presentation.xml.rels',
    'ppt/slides/slide1.xml',
    'ppt/slides/_rels/slide1.xml.rels',
    'ppt/slides/slide2.xml',
    'ppt/slides/_rels/slide2.xml.rels',
    'ppt/slideMasters/slideMaster1.xml',
    'ppt/slideMasters/_rels/slideMaster1.xml.rels',
    'ppt/slideLayouts/slideLayout1.xml',
    'ppt/slideLayouts/_rels/slideLayout1.xml.rels',
    'ppt/theme/theme1.xml',
    'docProps/app.xml',
    'docProps/core.xml',
  ]) {
    assert.ok(files[required], `missing required part ${required}`)
  }
})

test('the package root relationships point at the presentation and doc properties', () => {
  const { text } = unzip({ title: 'T', slides: [textSlide('x')] })
  const rels = text('_rels/.rels')
  assert.ok(rels.includes('Target="ppt/presentation.xml"'))
  assert.ok(rels.includes('Target="docProps/app.xml"'))
  assert.ok(rels.includes('Target="docProps/core.xml"'))
})

test('slide part count, presentation slide list, and app.xml all match the input count', () => {
  for (const n of [0, 1, 3]) {
    const slides = Array.from({ length: n }, (_v, i) => textSlide(`s${i}`))
    const { files, text } = unzip({ title: 'T', slides })
    const parts = Object.keys(files).filter(k => /^ppt\/slides\/slide\d+\.xml$/.test(k))
    assert.equal(parts.length, n, `slide parts for n=${n}`)
    const pres = text('ppt/presentation.xml')
    assert.equal((pres.match(/<p:sldId /g) ?? []).length, n, `sldId entries for n=${n}`)
    assert.ok(text('docProps/app.xml').includes(`<Slides>${n}</Slides>`))
  }
})

test('every relationship target resolves to a part that exists in the zip', () => {
  const deck: Deck = {
    title: 'T',
    slides: [
      { texts: [{ x: 0, y: 0, w: 2, h: 1, runs: [{ text: 'a' }] }], pictures: [{ x: 0, y: 0, w: 1, h: 1, png: PNG }], notes: 'note' },
      textSlide('b'),
    ],
  }
  const { files, text } = unzip(deck)
  const relsFiles = Object.keys(files).filter(k => k.endsWith('.rels'))
  assert.ok(relsFiles.length >= 5)
  for (const relsPath of relsFiles) {
    const targets = [...text(relsPath).matchAll(/Target="([^"]+)"/g)].map(m => m[1])
    assert.ok(targets.length > 0, `${relsPath} has no relationships`)
    for (const target of targets) {
      const resolved = resolveRelTarget(relsPath, target)
      assert.ok(files[resolved], `${relsPath} points at missing part ${target} (resolved ${resolved})`)
    }
  }
})

test('[Content_Types].xml declares every override against an existing part, and covers every slide', () => {
  const deck: Deck = { title: 'T', slides: [{ ...textSlide('a'), notes: 'n' }, textSlide('b')] }
  const { files, text } = unzip(deck)
  const ct = text('[Content_Types].xml')
  assert.ok(ct.includes('<Default Extension="png" ContentType="image/png"/>'))
  assert.ok(ct.includes('<Default Extension="rels"'))
  for (const [, partName] of ct.matchAll(/PartName="\/([^"]+)"/g)) {
    assert.ok(files[partName], `override for missing part ${partName}`)
  }
  for (const part of Object.keys(files).filter(k => /^ppt\/slides\/slide\d+\.xml$/.test(k))) {
    assert.ok(ct.includes(`PartName="/${part}"`), `no content-type override for ${part}`)
    assert.ok(new RegExp(`PartName="/${part}" ContentType="[^"]*presentationml\\.slide\\+xml"`).test(ct))
  }
})

test('the presentation declares the 16:9 slide size in EMU', () => {
  const { text } = unzip({ title: 'T', slides: [textSlide('x')] })
  const pres = text('ppt/presentation.xml')
  assert.ok(pres.includes(`<p:sldSz cx="${Math.round(SLIDE_W_IN * 914400)}" cy="${Math.round(SLIDE_H_IN * 914400)}"/>`))
})

test('an empty deck still produces a valid, parseable package', () => {
  const { files, text } = unzip({ title: 'Empty', slides: [] })
  assert.ok(files['ppt/presentation.xml'])
  assert.ok(text('ppt/presentation.xml').includes('<p:sldIdLst></p:sldIdLst>'))
  assert.ok(text('docProps/app.xml').includes('<Slides>0</Slides>'))
})

// ---------------------------------------------------------------------------
// Slide content
// ---------------------------------------------------------------------------

test('slide, presentation, and doc-props XML are well-formed', () => {
  const deck: Deck = {
    title: 'T & Co',
    slides: [{
      background: '#0f172a',
      rects: [{ x: 0, y: 0, w: 1, h: 1, fill: '#8b5cf6' }],
      texts: [{ x: 1, y: 1, w: 5, h: 1, runs: [{ text: 'hi', bold: true }, { text: ' there' }], align: 'ctr' }],
      pictures: [{ x: 2, y: 2, w: 3, h: 2, png: PNG }],
      notes: 'line1\nline2',
    }],
  }
  const { text } = unzip(deck)
  for (const part of ['ppt/slides/slide1.xml', 'ppt/presentation.xml', 'ppt/notesSlides/notesSlide1.xml', 'docProps/core.xml', '[Content_Types].xml']) {
    assertWellFormedXml(text(part), part)
  }
})

test('text boxes carry position in EMU, point size ×100, bold flag, and color', () => {
  const deck: Deck = {
    title: 'T',
    slides: [{ texts: [{ x: 1, y: 2, w: 5, h: 1.5, runs: [{ text: 'Title' }], size: 22, bold: true, color: '#ff0000' }] }],
  }
  const slide = unzip(deck).text('ppt/slides/slide1.xml')
  assert.ok(slide.includes('<a:off x="914400" y="1828800"/>'), 'x/y inches must convert to EMU')
  assert.ok(slide.includes(`cx="${Math.round(5 * 914400)}" cy="${Math.round(1.5 * 914400)}"`))
  assert.ok(slide.includes('sz="2200"'), '22pt must serialise as sz=2200')
  assert.ok(slide.includes(' b="1"'), 'bold must be set')
  assert.ok(slide.includes('<a:srgbClr val="FF0000"/>'), 'color must be uppercase hex without #')
  assert.ok(slide.includes('<a:t>Title</a:t>'))
})

test('per-run size, bold, and color override the box defaults', () => {
  const deck: Deck = {
    title: 'T',
    slides: [{
      texts: [{
        x: 0, y: 0, w: 5, h: 1, size: 18, color: '#222222',
        runs: [{ text: 'big', size: 30, bold: true, color: '#00ff00' }, { text: 'default' }],
      }],
    }],
  }
  const slide = unzip(deck).text('ppt/slides/slide1.xml')
  assert.ok(/sz="3000" b="1"[^>]*>.{0,80}?<a:srgbClr val="00FF00"/s.test(slide), 'run override serialised')
  assert.ok(slide.includes('sz="1800"'), 'box default applies to the second run')
})

test('slide background and rects use the given fills', () => {
  const deck: Deck = {
    title: 'T',
    slides: [{ background: '#ffffff', rects: [{ x: 0, y: 7, w: 13.333, h: 0.35, fill: '#8b5cf6' }] }],
  }
  const slide = unzip(deck).text('ppt/slides/slide1.xml')
  assert.ok(slide.includes('<p:bg><p:bgPr><a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill>'))
  assert.ok(slide.includes('<a:srgbClr val="8B5CF6"/>'))
})

test('XML-special characters in titles, text, and notes are escaped, never raw', () => {
  const hostile = `<x> & "q" 'a'`
  const deck: Deck = {
    title: `T ${hostile}`,
    author: `A ${hostile}`,
    slides: [{ ...textSlide(`R ${hostile}`), notes: `N ${hostile}` }],
  }
  const { text } = unzip(deck)
  const core = text('docProps/core.xml')
  assert.ok(core.includes('T &lt;x&gt; &amp; &quot;q&quot;'), 'title escaped in core.xml')
  assert.ok(core.includes('A &lt;x&gt;'), 'creator escaped in core.xml')
  const slide = text('ppt/slides/slide1.xml')
  assert.ok(slide.includes('<a:t>R &lt;x&gt; &amp; &quot;q&quot;'), 'run text escaped')
  assert.ok(!slide.includes('<x>'), 'raw markup must not appear in the slide')
  const notes = text('ppt/notesSlides/notesSlide1.xml')
  assert.ok(notes.includes('N &lt;x&gt; &amp; &quot;q&quot;'), 'notes text escaped')
  // Apostrophes are legal in XML text content and pass through unchanged.
  assert.ok(slide.includes(`&quot;q&quot; 'a'`))
})

// ---------------------------------------------------------------------------
// Pictures
// ---------------------------------------------------------------------------

test('picture bytes are embedded verbatim as PNG media parts with matching relationships', () => {
  const deck: Deck = {
    title: 'T',
    slides: [
      { pictures: [{ x: 0, y: 0, w: 4, h: 3, png: PNG }] },
      { pictures: [{ x: 1, y: 1, w: 2, h: 2, png: PNG2 }] },
    ],
  }
  const { files, text } = unzip(deck)
  assert.deepEqual(files['ppt/media/image1.png'], PNG, 'slide 1 bytes embedded unchanged')
  assert.deepEqual(files['ppt/media/image2.png'], PNG2, 'slide 2 gets the next media index')

  const slide1 = text('ppt/slides/slide1.xml')
  const embed = slide1.match(/r:embed="(rId\d+)"/)
  assert.ok(embed, 'slide must reference its picture by relationship id')
  const rels1 = text('ppt/slides/_rels/slide1.xml.rels')
  assert.ok(
    new RegExp(`Id="${embed[1]}" Type="[^"]*/image" Target="\\.\\./media/image1\\.png"`).test(rels1),
    'the embed id must map to the image relationship',
  )
})

test('two pictures on one slide get distinct relationship ids and media parts', () => {
  const deck: Deck = {
    title: 'T',
    slides: [{ pictures: [{ x: 0, y: 0, w: 1, h: 1, png: PNG }, { x: 2, y: 0, w: 1, h: 1, png: PNG2 }] }],
  }
  const { files, text } = unzip(deck)
  assert.deepEqual(files['ppt/media/image1.png'], PNG)
  assert.deepEqual(files['ppt/media/image2.png'], PNG2)
  const embeds = [...text('ppt/slides/slide1.xml').matchAll(/r:embed="(rId\d+)"/g)].map(m => m[1])
  assert.equal(embeds.length, 2)
  assert.notEqual(embeds[0], embeds[1])
})

// ---------------------------------------------------------------------------
// Notes
// ---------------------------------------------------------------------------

test('notes produce a notes slide, notes master, and content-type overrides only for noted slides', () => {
  const deck: Deck = { title: 'T', slides: [textSlide('no notes'), { ...textSlide('with'), notes: 'first\nsecond' }] }
  const { files, text } = unzip(deck)
  assert.equal(files['ppt/notesSlides/notesSlide1.xml'], undefined, 'slide 1 has no notes part')
  assert.ok(files['ppt/notesSlides/notesSlide2.xml'], 'slide 2 has a notes part')
  assert.ok(files['ppt/notesMasters/notesMaster1.xml'])

  const notes = text('ppt/notesSlides/notesSlide2.xml')
  assert.ok(notes.includes('<a:t>first</a:t>'), 'first note line present')
  assert.ok(notes.includes('<a:t>second</a:t>'), 'newline splits into separate paragraphs')

  // The notes slide links back to its slide and to the notes master.
  const notesRels = text('ppt/notesSlides/_rels/notesSlide2.xml.rels')
  assert.ok(notesRels.includes('Target="../slides/slide2.xml"'))
  assert.ok(notesRels.includes('Target="../notesMasters/notesMaster1.xml"'))

  // The presentation registers the notes master; content types cover the new parts.
  assert.ok(text('ppt/_rels/presentation.xml.rels').includes('Target="notesMasters/notesMaster1.xml"'))
  assert.ok(text('ppt/presentation.xml').includes('<p:notesMasterIdLst>'))
  const ct = text('[Content_Types].xml')
  assert.ok(ct.includes('PartName="/ppt/notesSlides/notesSlide2.xml"'))
  assert.ok(!ct.includes('PartName="/ppt/notesSlides/notesSlide1.xml"'))
})

test('a deck without notes carries no notes machinery at all', () => {
  const { files, text } = unzip({ title: 'T', slides: [textSlide('a'), textSlide('b')] })
  assert.equal(Object.keys(files).filter(k => k.includes('notes')).length, 0)
  assert.ok(!text('ppt/presentation.xml').includes('notesMasterIdLst'))
  assert.ok(!text('[Content_Types].xml').includes('notesSlide'))
})
