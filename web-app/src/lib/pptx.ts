// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Minimal PPTX (OOXML) writer.
 *
 * Supports exactly what the deck export needs: 16:9 slides with a solid
 * background, positioned text boxes, PNG pictures, and speaker notes. Files
 * open in PowerPoint, Keynote, and Google Slides. Written in-house so the
 * renderer carries no PPTX library with a transitive audit finding; the only
 * dependency is `fflate` for the ZIP container.
 *
 * Units: the public API takes inches; OOXML uses EMU (914400 per inch).
 */

import { zipSync, strToU8 } from 'fflate'

export const SLIDE_W_IN = 13.333
export const SLIDE_H_IN = 7.5
const EMU = 914400

export type TextRun = { text: string; bold?: boolean; color?: string; size?: number }
export type TextBox = {
  x: number; y: number; w: number; h: number
  runs: TextRun[]
  align?: 'l' | 'ctr' | 'r'
  valign?: 't' | 'ctr' | 'b'
  /** default paragraph font size in points */
  size?: number
  color?: string
  bold?: boolean
  font?: string
}
export type Picture = {
  x: number; y: number; w: number; h: number
  /** raw PNG bytes */
  png: Uint8Array
}
export type Rect = { x: number; y: number; w: number; h: number; fill: string }
export type Slide = {
  background?: string
  rects?: Rect[]
  texts?: TextBox[]
  pictures?: Picture[]
  notes?: string
}
export type Deck = {
  title: string
  author?: string
  slides: Slide[]
}

const emu = (inches: number) => Math.round(inches * EMU)
const hex = (c: string) => c.replace('#', '').toUpperCase().padEnd(6, '0').slice(0, 6)
const esc = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')

const XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
const NS_P = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
const REL = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
const CT = 'application/vnd.openxmlformats-officedocument'

function xfrm(b: { x: number; y: number; w: number; h: number }) {
  return `<a:xfrm><a:off x="${emu(b.x)}" y="${emu(b.y)}"/><a:ext cx="${emu(b.w)}" cy="${emu(b.h)}"/></a:xfrm>`
}

function rectXml(id: number, r: Rect) {
  return `<p:sp><p:nvSpPr><p:cNvPr id="${id}" name="Rect ${id}"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>` +
    `<p:spPr>${xfrm(r)}<a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:solidFill><a:srgbClr val="${hex(r.fill)}"/></a:solidFill><a:ln><a:noFill/></a:ln></p:spPr></p:sp>`
}

function textXml(id: number, t: TextBox) {
  const anchor = t.valign ?? 't'
  const font = t.font ?? 'Calibri'
  const runs = t.runs.map(r => {
    const size = Math.round((r.size ?? t.size ?? 18) * 100)
    const color = hex(r.color ?? t.color ?? '#222222')
    const bold = (r.bold ?? t.bold) ? ' b="1"' : ''
    return `<a:r><a:rPr lang="en-US" sz="${size}"${bold} dirty="0"><a:solidFill><a:srgbClr val="${color}"/></a:solidFill><a:latin typeface="${esc(font)}"/></a:rPr><a:t>${esc(r.text)}</a:t></a:r>`
  }).join('')
  return `<p:sp><p:nvSpPr><p:cNvPr id="${id}" name="Text ${id}"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr>` +
    `<p:spPr>${xfrm(t)}<a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:noFill/></p:spPr>` +
    `<p:txBody><a:bodyPr wrap="square" lIns="0" tIns="0" rIns="0" bIns="0" anchor="${anchor}"><a:normAutofit/></a:bodyPr><a:lstStyle/>` +
    `<a:p><a:pPr algn="${t.align ?? 'l'}"/>${runs}</a:p></p:txBody></p:sp>`
}

function picXml(id: number, p: Picture, rId: string) {
  return `<p:pic><p:nvPicPr><p:cNvPr id="${id}" name="Picture ${id}"/><p:cNvPicPr><a:picLocks noChangeAspect="1"/></p:cNvPicPr><p:nvPr/></p:nvPicPr>` +
    `<p:blipFill><a:blip r:embed="${rId}"/><a:stretch><a:fillRect/></a:stretch></p:blipFill>` +
    `<p:spPr>${xfrm(p)}<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic>`
}

function slideXml(s: Slide, picRIds: string[]) {
  let id = 2
  const shapes: string[] = []
  for (const r of s.rects ?? []) shapes.push(rectXml(id++, r))
  ;(s.pictures ?? []).forEach((p, i) => shapes.push(picXml(id++, p, picRIds[i])))
  for (const t of s.texts ?? []) shapes.push(textXml(id++, t))
  const bg = s.background ? `<p:bg><p:bgPr><a:solidFill><a:srgbClr val="${hex(s.background)}"/></a:solidFill><a:effectLst/></p:bgPr></p:bg>` : ''
  return XML + `<p:sld ${NS_P}><p:cSld>${bg}<p:spTree>` +
    `<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>` +
    shapes.join('') + `</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>`
}

function notesSlideXml(text: string, slideNo: number) {
  const paras = text.split('\n').map(line =>
    `<a:p><a:r><a:rPr lang="en-US" sz="1200" dirty="0"/><a:t>${esc(line)}</a:t></a:r></a:p>`).join('')
  return XML + `<p:notes ${NS_P}><p:cSld><p:spTree>` +
    `<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>` +
    `<p:sp><p:nvSpPr><p:cNvPr id="2" name="Slide Image Placeholder 1"/><p:cNvSpPr><a:spLocks noGrp="1" noRot="1" noChangeAspect="1"/></p:cNvSpPr><p:nvPr><p:ph type="sldImg"/></p:nvPr></p:nvSpPr><p:spPr/></p:sp>` +
    `<p:sp><p:nvSpPr><p:cNvPr id="3" name="Notes Placeholder 2"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr><p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr><p:spPr/><p:txBody><a:bodyPr/><a:lstStyle/>${paras}</p:txBody></p:sp>` +
    `<p:sp><p:nvSpPr><p:cNvPr id="4" name="Slide Number Placeholder 3"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr><p:nvPr><p:ph type="sldNum" sz="quarter" idx="10"/></p:nvPr></p:nvSpPr><p:spPr/><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:fld id="{B7A1C2D3-0000-4000-8000-000000000001}" type="slidenum"><a:rPr lang="en-US"/><a:t>${slideNo}</a:t></a:fld></a:p></p:txBody></p:sp>` +
    `</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:notes>`
}

const EMPTY_TREE = `<p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr></p:spTree>`
const CLR_MAP = '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
const TXSTYLES = '<p:txStyles><p:titleStyle><a:lvl1pPr><a:defRPr sz="4400"/></a:lvl1pPr></p:titleStyle><p:bodyStyle><a:lvl1pPr><a:defRPr sz="1800"/></a:lvl1pPr></p:bodyStyle><p:otherStyle><a:lvl1pPr><a:defRPr sz="1800"/></a:lvl1pPr></p:otherStyle></p:txStyles>'

const SLIDE_MASTER = XML + `<p:sldMaster ${NS_P}><p:cSld>${EMPTY_TREE}</p:cSld>${CLR_MAP}<p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst>${TXSTYLES}</p:sldMaster>`
const SLIDE_LAYOUT = XML + `<p:sldLayout ${NS_P} type="blank" preserve="1"><p:cSld name="Blank">${EMPTY_TREE}</p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>`
const NOTES_MASTER = XML + `<p:notesMaster ${NS_P}><p:cSld>${EMPTY_TREE}</p:cSld>${CLR_MAP}<p:notesStyle><a:lvl1pPr><a:defRPr sz="1200"/></a:lvl1pPr></p:notesStyle></p:notesMaster>`

const THEME = XML + `<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="Deck"><a:themeElements>` +
  `<a:clrScheme name="Deck"><a:dk1><a:srgbClr val="000000"/></a:dk1><a:lt1><a:srgbClr val="FFFFFF"/></a:lt1><a:dk2><a:srgbClr val="44546A"/></a:dk2><a:lt2><a:srgbClr val="E7E6E6"/></a:lt2><a:accent1><a:srgbClr val="4472C4"/></a:accent1><a:accent2><a:srgbClr val="ED7D31"/></a:accent2><a:accent3><a:srgbClr val="A5A5A5"/></a:accent3><a:accent4><a:srgbClr val="FFC000"/></a:accent4><a:accent5><a:srgbClr val="5B9BD5"/></a:accent5><a:accent6><a:srgbClr val="70AD47"/></a:accent6><a:hlink><a:srgbClr val="0563C1"/></a:hlink><a:folHlink><a:srgbClr val="954F72"/></a:folHlink></a:clrScheme>` +
  `<a:fontScheme name="Deck"><a:majorFont><a:latin typeface="Calibri"/><a:ea typeface=""/><a:cs typeface=""/></a:majorFont><a:minorFont><a:latin typeface="Calibri"/><a:ea typeface=""/><a:cs typeface=""/></a:minorFont></a:fontScheme>` +
  `<a:fmtScheme name="Deck"><a:fillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:fillStyleLst><a:lnStyleLst><a:ln w="6350"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="12700"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="19050"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln></a:lnStyleLst><a:effectStyleLst><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle></a:effectStyleLst><a:bgFillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:bgFillStyleLst></a:fmtScheme>` +
  `</a:themeElements></a:theme>`

function rels(entries: { id: string; type: string; target: string }[]) {
  return XML + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' +
    entries.map(e => `<Relationship Id="${e.id}" Type="${e.type.startsWith('http') ? e.type : `${REL}/${e.type}`}" Target="${e.target}"/>`).join('') + '</Relationships>'
}

/** Build a PPTX file. Returns the ZIP bytes. */
export function buildPptx(deck: Deck): Uint8Array {
  const files: Record<string, Uint8Array> = {}
  const put = (name: string, content: string | Uint8Array) => { files[name] = typeof content === 'string' ? strToU8(content) : content }

  const n = deck.slides.length
  const now = new Date().toISOString().replace(/\.\d{3}Z$/, 'Z')
  const hasNotes = deck.slides.some(s => s.notes)
  let mediaIdx = 0

  deck.slides.forEach((slide, i) => {
    const no = i + 1
    const relEntries = [{ id: 'rId1', type: 'slideLayout', target: '../slideLayouts/slideLayout1.xml' }]
    const picRIds: string[] = []
    let rId = 2
    for (const p of slide.pictures ?? []) {
      mediaIdx += 1
      const media = `image${mediaIdx}.png`
      put(`ppt/media/${media}`, p.png)
      const id = `rId${rId++}`
      picRIds.push(id)
      relEntries.push({ id, type: 'image', target: `../media/${media}` })
    }
    if (slide.notes) {
      relEntries.push({ id: `rId${rId++}`, type: 'notesSlide', target: `../notesSlides/notesSlide${no}.xml` })
      put(`ppt/notesSlides/notesSlide${no}.xml`, notesSlideXml(slide.notes, no))
      put(`ppt/notesSlides/_rels/notesSlide${no}.xml.rels`, rels([
        { id: 'rId1', type: 'notesMaster', target: '../notesMasters/notesMaster1.xml' },
        { id: 'rId2', type: 'slide', target: `../slides/slide${no}.xml` },
      ]))
    }
    put(`ppt/slides/slide${no}.xml`, slideXml(slide, picRIds))
    put(`ppt/slides/_rels/slide${no}.xml.rels`, rels(relEntries))
  })

  put('ppt/slideMasters/slideMaster1.xml', SLIDE_MASTER)
  put('ppt/slideMasters/_rels/slideMaster1.xml.rels', rels([
    { id: 'rId1', type: 'slideLayout', target: '../slideLayouts/slideLayout1.xml' },
    { id: 'rId2', type: 'theme', target: '../theme/theme1.xml' },
  ]))
  put('ppt/slideLayouts/slideLayout1.xml', SLIDE_LAYOUT)
  put('ppt/slideLayouts/_rels/slideLayout1.xml.rels', rels([{ id: 'rId1', type: 'slideMaster', target: '../slideMasters/slideMaster1.xml' }]))
  put('ppt/theme/theme1.xml', THEME)
  if (hasNotes) {
    put('ppt/notesMasters/notesMaster1.xml', NOTES_MASTER)
    put('ppt/notesMasters/_rels/notesMaster1.xml.rels', rels([{ id: 'rId1', type: 'theme', target: '../theme/theme2.xml' }]))
    put('ppt/theme/theme2.xml', THEME)
  }

  const presRels = [{ id: 'rId1', type: 'slideMaster', target: 'slideMasters/slideMaster1.xml' }]
  let presRid = 2
  const sldIds: string[] = []
  deck.slides.forEach((_s, i) => {
    const id = `rId${presRid++}`
    presRels.push({ id, type: 'slide', target: `slides/slide${i + 1}.xml` })
    sldIds.push(`<p:sldId id="${256 + i}" r:id="${id}"/>`)
  })
  let notesMasterIdLst = ''
  if (hasNotes) {
    const id = `rId${presRid++}`
    presRels.push({ id, type: 'notesMaster', target: 'notesMasters/notesMaster1.xml' })
    notesMasterIdLst = `<p:notesMasterIdLst><p:notesMasterId r:id="${id}"/></p:notesMasterIdLst>`
  }
  presRels.push({ id: `rId${presRid++}`, type: 'theme', target: 'theme/theme1.xml' })

  put('ppt/presentation.xml', XML + `<p:presentation ${NS_P} saveSubsetFonts="1">` +
    `<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>${notesMasterIdLst}` +
    `<p:sldIdLst>${sldIds.join('')}</p:sldIdLst>` +
    `<p:sldSz cx="${emu(SLIDE_W_IN)}" cy="${emu(SLIDE_H_IN)}"/><p:notesSz cx="6858000" cy="9144000"/>` +
    `<p:defaultTextStyle><a:defPPr><a:defRPr lang="en-US"/></a:defPPr></p:defaultTextStyle></p:presentation>`)
  put('ppt/_rels/presentation.xml.rels', rels(presRels))

  put('_rels/.rels', rels([
    { id: 'rId1', type: 'officeDocument', target: 'ppt/presentation.xml' },
    { id: 'rId2', type: 'extended-properties', target: 'docProps/app.xml' },
    { id: 'rId3', type: 'http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties', target: 'docProps/core.xml' },
  ]))

  put('docProps/app.xml', XML + `<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"><Application>No-Code Frontend Builder</Application><Slides>${n}</Slides><PresentationFormat>Widescreen</PresentationFormat></Properties>`)
  put('docProps/core.xml', XML + `<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">` +
    `<dc:title>${esc(deck.title)}</dc:title><dc:creator>${esc(deck.author ?? 'No-Code Frontend Builder')}</dc:creator>` +
    `<dcterms:created xsi:type="dcterms:W3CDTF">${now}</dcterms:created><dcterms:modified xsi:type="dcterms:W3CDTF">${now}</dcterms:modified></cp:coreProperties>`)

  const overrides: string[] = [
    `<Override PartName="/ppt/presentation.xml" ContentType="${CT}.presentationml.presentation.main+xml"/>`,
    `<Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="${CT}.presentationml.slideMaster+xml"/>`,
    `<Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="${CT}.presentationml.slideLayout+xml"/>`,
    `<Override PartName="/ppt/theme/theme1.xml" ContentType="${CT}.theme+xml"/>`,
    `<Override PartName="/docProps/app.xml" ContentType="${CT}.extended-properties+xml"/>`,
    `<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>`,
  ]
  deck.slides.forEach((s, i) => {
    overrides.push(`<Override PartName="/ppt/slides/slide${i + 1}.xml" ContentType="${CT}.presentationml.slide+xml"/>`)
    if (s.notes) overrides.push(`<Override PartName="/ppt/notesSlides/notesSlide${i + 1}.xml" ContentType="${CT}.presentationml.notesSlide+xml"/>`)
  })
  if (hasNotes) {
    overrides.push(`<Override PartName="/ppt/notesMasters/notesMaster1.xml" ContentType="${CT}.presentationml.notesMaster+xml"/>`)
    overrides.push(`<Override PartName="/ppt/theme/theme2.xml" ContentType="${CT}.theme+xml"/>`)
  }
  put('[Content_Types].xml', XML + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">' +
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>' +
    '<Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/>' +
    overrides.join('') + '</Types>')

  return zipSync(files, { level: 6 })
}
