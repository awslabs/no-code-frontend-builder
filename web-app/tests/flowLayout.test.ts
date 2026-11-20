// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  layoutFlow, flowToSvg, svgToHtml, svgSize, NODE_W, NODE_H,
  type FlowRoute, type FlowEdge,
} from '../src/lib/flowLayout.ts'

const route = (path: string, label = path): FlowRoute => ({ path, component: null, label })

// The tests tsconfig only includes tests/, not src/types/preload.d.ts where
// the Electron preload bridge is declared, so flowLayout.ts needs this minimal
// equivalent here.
declare global {
  interface Window {
    noCodeFrontendBuilder?: {
      renderImage?: (html: string, options: { width: number; height: number }) => Promise<{ success: boolean; data?: string; error?: string }>
    }
  }
}
const edge = (from: string, to: string, label = ''): FlowEdge => ({ from, to, label })

const nodeByPath = (layout: ReturnType<typeof layoutFlow>, path: string) => {
  const n = layout.nodes.find(n => n.path === path)
  assert.ok(n, `expected a node for ${path}`)
  return n
}

/**
 * Minimal XML well-formedness check for the generated SVG: every opening tag
 * must be closed in order, and text content between tags must contain no raw
 * `<` and no `&` that is not part of an entity. The generator never emits
 * comments, CDATA, or `>` inside attribute values, so `<[^>]*>` tokenisation
 * is sound here.
 */
function assertWellFormedXml(xml: string) {
  const tokens = xml.match(/<[^>]*>/g) ?? []
  assert.ok(tokens.length > 0, 'expected at least one tag')
  const stack: string[] = []
  for (const tok of tokens) {
    if (tok.startsWith('<?')) continue
    if (tok.startsWith('</')) {
      const name = tok.slice(2, -1).trim()
      assert.equal(stack.pop(), name, `mismatched closing tag ${name}`)
    } else if (!tok.endsWith('/>')) {
      const m = tok.slice(1).match(/^[^\s/>]+/)
      assert.ok(m, `unparseable tag ${tok}`)
      stack.push(m[0])
    }
  }
  assert.deepEqual(stack, [], 'unclosed tags remain')
  const textOnly = xml.replace(/<[^>]*>/g, '')
  assert.ok(!textOnly.includes('<'), 'raw < in text content')
  assert.ok(!/&(?!amp;|lt;|gt;|quot;|apos;|#)/.test(textOnly), 'unescaped & in text content')
}

// ---------------------------------------------------------------------------
// layoutFlow
// ---------------------------------------------------------------------------

test('empty graph produces no nodes or edges but a non-degenerate canvas', () => {
  const layout = layoutFlow([], [])
  assert.deepEqual(layout.nodes, [])
  assert.deepEqual(layout.edges, [])
  // One empty column: the export canvas still has the footprint of a single cell.
  assert.equal(layout.width, NODE_W)
  assert.equal(layout.height, NODE_H)
})

test('a simple chain is layered by distance from the entry route', () => {
  const layout = layoutFlow(
    [route('/'), route('/a'), route('/b')],
    [edge('/', '/a'), edge('/a', '/b')],
  )
  assert.equal(nodeByPath(layout, '/').depth, 0)
  assert.equal(nodeByPath(layout, '/a').depth, 1)
  assert.equal(nodeByPath(layout, '/b').depth, 2)
  // Columns advance left to right with uniform spacing.
  const xs = ['/', '/a', '/b'].map(p => nodeByPath(layout, p).x)
  assert.ok(xs[0] < xs[1] && xs[1] < xs[2], 'x must increase with depth')
  assert.equal(xs[1] - xs[0], xs[2] - xs[1], 'column spacing must be uniform')
  // A one-node-per-column chain sits on a single row.
  const ys = new Set(layout.nodes.map(n => n.y))
  assert.equal(ys.size, 1)
  // The declared width covers the last column exactly.
  assert.equal(layout.width, xs[2] + NODE_W)
  assert.equal(layout.height, NODE_H)
  // Both edges survive.
  assert.equal(layout.edges.length, 2)
})

test('layer assignment uses the shortest path, not the longest', () => {
  // /b is reachable both directly (depth 1) and via /a (depth 2).
  const layout = layoutFlow(
    [route('/'), route('/a'), route('/b')],
    [edge('/', '/a'), edge('/a', '/b'), edge('/', '/b')],
  )
  assert.equal(nodeByPath(layout, '/b').depth, 1)
})

test('a branch stacks siblings in one column without overlap and centers the root', () => {
  const layout = layoutFlow(
    [route('/'), route('/a'), route('/b')],
    [edge('/', '/a'), edge('/', '/b')],
  )
  const a = nodeByPath(layout, '/a')
  const b = nodeByPath(layout, '/b')
  assert.equal(a.depth, 1)
  assert.equal(b.depth, 1)
  assert.equal(a.x, b.x, 'siblings share a column')
  assert.ok(Math.abs(a.y - b.y) >= NODE_H, 'siblings must not overlap vertically')
  // The two-node column fills the canvas height; the root is vertically centered.
  assert.equal(Math.max(a.y, b.y) + NODE_H, layout.height, 'tallest column must span the full height')
  assert.equal(Math.min(a.y, b.y), 0, 'tallest column starts at the top')
  assert.equal(nodeByPath(layout, '/').y, (layout.height - NODE_H) / 2)
})

test('a cycle terminates and keeps the back edge', () => {
  const layout = layoutFlow(
    [route('/'), route('/a')],
    [edge('/', '/a'), edge('/a', '/')],
  )
  assert.equal(nodeByPath(layout, '/').depth, 0)
  assert.equal(nodeByPath(layout, '/a').depth, 1)
  assert.equal(layout.edges.length, 2)
  assert.ok(layout.edges.some(e => e.from === '/a' && e.to === '/'), 'back edge retained')
})

test('self-loops and edges to unknown routes are dropped', () => {
  const layout = layoutFlow(
    [route('/'), route('/a')],
    [edge('/', '/'), edge('/', '/ghost'), edge('/ghost', '/a'), edge('/', '/a')],
  )
  assert.deepEqual(layout.edges, [edge('/', '/a')])
})

test('a disconnected route lands in a column after every reachable one', () => {
  const layout = layoutFlow(
    [route('/'), route('/a'), route('/orphan')],
    [edge('/', '/a')],
  )
  const orphan = nodeByPath(layout, '/orphan')
  const reachableDepths = ['/', '/a'].map(p => nodeByPath(layout, p).depth)
  assert.ok(orphan.depth > Math.max(...reachableDepths), 'orphan must sit past all reachable columns')
  assert.ok(orphan.x > Math.max(...['/', '/a'].map(p => nodeByPath(layout, p).x)))
})

test('without a "/" route, the first route becomes the entry', () => {
  const layout = layoutFlow(
    [route('/home'), route('/next')],
    [edge('/home', '/next')],
  )
  assert.equal(nodeByPath(layout, '/home').depth, 0)
  assert.equal(nodeByPath(layout, '/next').depth, 1)
})

test('nodes come back sorted by depth, then by vertical position', () => {
  const layout = layoutFlow(
    [route('/b2'), route('/'), route('/b1')],
    [edge('/', '/b1'), edge('/', '/b2')],
  )
  for (let i = 1; i < layout.nodes.length; i++) {
    const prev = layout.nodes[i - 1]
    const cur = layout.nodes[i]
    assert.ok(
      prev.depth < cur.depth || (prev.depth === cur.depth && prev.y <= cur.y),
      `nodes[${i}] out of order`,
    )
  }
})

test('the same input yields an identical layout and identical SVG (deterministic)', () => {
  const routes = [route('/'), route('/a'), route('/b'), route('/lost')]
  const edges = [edge('/', '/a', 'go'), edge('/a', '/b'), edge('/b', '/', 'back')]
  const first = layoutFlow(routes, edges)
  const second = layoutFlow(routes, edges)
  assert.deepEqual(second, first)
  const svg1 = flowToSvg(first, { '/a': 'data:image/png;base64,AAAA' }, { title: 'Flows' })
  const svg2 = flowToSvg(second, { '/a': 'data:image/png;base64,AAAA' }, { title: 'Flows' })
  assert.equal(svg1, svg2)
})

// ---------------------------------------------------------------------------
// flowToSvg
// ---------------------------------------------------------------------------

const simpleLayout = () => layoutFlow(
  [route('/'), route('/a', 'Details')],
  [edge('/', '/a', 'open details')],
)

test('SVG escapes < & and " in the title, labels, and paths', () => {
  const hostile = '<script>&"boom"'
  const layout = layoutFlow(
    [route('/x?a&b="q"', hostile)],
    [],
  )
  const svg = flowToSvg(layout, {}, { title: `T ${hostile}` })
  assert.ok(!svg.includes('<script>'), 'raw <script> must not appear')
  assert.ok(svg.includes('&lt;script&gt;'), 'label < must be entity-escaped')
  assert.ok(svg.includes('&amp;&quot;boom&quot;'), '& and " must be entity-escaped')
  assert.ok(svg.includes('T &lt;script&gt;'), 'title must be escaped too')
  assert.ok(svg.includes('/x?a&amp;b=&quot;q&quot;'), 'path text must be escaped')
  assertWellFormedXml(svg)
})

test('SVG escapes edge labels', () => {
  const layout = layoutFlow(
    [route('/'), route('/a')],
    [edge('/', '/a', 'a<b & "c"')],
  )
  const svg = flowToSvg(layout, {})
  assert.ok(svg.includes('a&lt;b &amp; &quot;c&quot;'))
  assert.ok(!svg.includes('a<b'))
  assertWellFormedXml(svg)
})

test('SVG output is well-formed for a busy graph (cycle, orphan, thumbs, dark, title)', () => {
  const layout = layoutFlow(
    [route('/'), route('/a'), route('/b'), route('/lost')],
    [edge('/', '/a', 'fwd'), edge('/a', '/b'), edge('/b', '/', 'back edge label')],
  )
  const svg = flowToSvg(layout, { '/': 'data:image/png;base64,AAAA' }, { dark: true, title: 'My prototype' })
  assertWellFormedXml(svg)
  assert.ok(svg.startsWith('<svg xmlns="http://www.w3.org/2000/svg"'))
  assert.ok(svg.endsWith('</svg>'))
})

test('every valid edge is drawn with an arrowhead', () => {
  const layout = layoutFlow(
    [route('/'), route('/a'), route('/b')],
    [edge('/', '/a'), edge('/a', '/b'), edge('/b', '/')],
  )
  const svg = flowToSvg(layout, {})
  const arrows = svg.match(/marker-end="url\(#arrow\)"/g) ?? []
  assert.equal(arrows.length, 3)
})

test('a route with a thumbnail gets an image; one without gets the placeholder', () => {
  const svg = flowToSvg(simpleLayout(), { '/': 'data:image/png;base64,AAAA' })
  assert.ok(svg.includes('<image href="data:image/png;base64,AAAA"'))
  assert.equal((svg.match(/No capture yet/g) ?? []).length, 1, 'exactly one placeholder for the route without a capture')
})

test('svgSize matches the width/height the SVG actually declares', () => {
  for (const withTitle of [true, false]) {
    const layout = simpleLayout()
    const svg = flowToSvg(layout, {}, withTitle ? { title: 'T' } : {})
    const m = svg.match(/^<svg [^>]*width="([\d.]+)" height="([\d.]+)"/)
    assert.ok(m, 'svg root must declare width/height')
    const size = svgSize(layout, withTitle)
    assert.equal(Number(m[1]), size.width, `width (title=${withTitle})`)
    assert.equal(Number(m[2]), size.height, `height (title=${withTitle})`)
  }
})

test('svgToHtml wraps the SVG in a page sized to the given pixels', () => {
  const html = svgToHtml('<svg xmlns="http://www.w3.org/2000/svg"></svg>', 640, 480)
  assert.ok(html.startsWith('<!doctype html>'))
  assert.ok(html.includes('<svg xmlns="http://www.w3.org/2000/svg"></svg>'))
  assert.ok(html.includes('width:640px'))
  assert.ok(html.includes('height:480px'))
})
