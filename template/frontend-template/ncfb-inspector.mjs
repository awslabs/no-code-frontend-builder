// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * No-Code Frontend Builder — Inline Element Inspector
 *
 * A Vite plugin that injects a lightweight inspector script into the generated
 * project's dev server. The script is inert until the parent renderer sends a
 * handshake message; it then highlights hovered elements and posts element
 * metadata back for chat-based commenting. It also carries the preview
 * controls: a dark/light override (ncfb:set-theme), a navigation mirror for the
 * split view (ncfb:navigate), and route-change reports to a subscribed parent
 * (ncfb:subscribe-routes -> ncfb:route-changed).
 *
 * The client script lives in the sibling ncfb-inspector.client.js as a real
 * JavaScript file — lint- and syntax-checkable (`node --check`) — instead of
 * a template literal, whose extra escaping layer made the code invisible to
 * tooling and produced real escaping bugs. It is read once at plugin load and
 * injected verbatim; there is no interpolation into the client source.
 *
 * Only active in serve mode — vite build and ZIP export never include it.
 */

import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

// ---------------------------------------------------------------------------
// Client script (runs in the browser inside the iframe)
// ---------------------------------------------------------------------------

const INSPECTOR_CLIENT = fs.readFileSync(
  path.join(path.dirname(fileURLToPath(import.meta.url)), 'ncfb-inspector.client.js'),
  'utf8',
)

// ---------------------------------------------------------------------------
// Vite plugin (runs in Node inside the dev server)
// ---------------------------------------------------------------------------

// Who may frame the preview. The packaged renderer is a file:// document
// (BrowserWindow.loadFile), the source-development renderer is the Vite app on
// a loopback port, and 'self' covers same-origin navigation inside the preview.
// Nothing else — in particular no remote page — may put this dev server in an
// <iframe>, so the ncfb-* clients' "trust window.parent" check can only ever be
// satisfied by a local builder.
// (No IPv6 literal: Chromium rejects 'http://[::1]:*' as a source expression
// and would disable the whole directive.)
export const FRAME_ANCESTORS = "frame-ancestors 'self' file: http://localhost:* http://127.0.0.1:*"

/**
 * Mutate the dev server's response headers in place: drop any X-Frame-Options
 * (the template used to ship the non-standard value ALLOWALL, which browsers
 * treat as "no protection") and install a frame-ancestors CSP. An existing CSP
 * keeps its other directives. Exported for tests.
 */
export function applyFrameHeaders(headers) {
  for (const key of Object.keys(headers)) {
    if (key.toLowerCase() === 'x-frame-options') delete headers[key]
  }
  const cspKey = Object.keys(headers).find((k) => k.toLowerCase() === 'content-security-policy')
  const existing = cspKey ? String(headers[cspKey]) : ''
  if (/frame-ancestors/i.test(existing)) return headers
  const merged = existing ? `${existing.replace(/;\s*$/, '')}; ${FRAME_ANCESTORS}` : FRAME_ANCESTORS
  if (cspKey) delete headers[cspKey]
  headers['Content-Security-Policy'] = merged
  return headers
}

export default function ncfbInspector() {
  let historyDirectory

  return {
    name: 'ncfb-inspector',
    apply: 'serve',

    // Runs for every generated project that registers this plugin, including
    // ones created before vite.config.ts stopped setting X-Frame-Options —
    // sync_preview_plugins refreshes this file on each start, vite.config.ts
    // is never touched.
    config(userConfig) {
      userConfig.server ??= {}
      userConfig.server.headers ??= {}
      applyFrameHeaders(userConfig.server.headers)
      if (userConfig.server.watch === null) return
      const watch = (userConfig.server.watch ??= {})
      const ignored = watch.ignored
      watch.ignored = [
        ...(Array.isArray(ignored) ? ignored : ignored === undefined ? [] : [ignored]),
        (file) => {
          const normalized = path.posix.normalize(file.replace(/\\/g, '/'))
          return historyDirectory !== undefined &&
            (normalized === historyDirectory || normalized.startsWith(`${historyDirectory}/`))
        },
      ]
    },

    configResolved(config) {
      // A history preview lives inside an ancestor's .history; only ignore
      // the resolved root's own history so that preview's sources stay watched.
      historyDirectory = path.posix.join(config.root.replace(/\\/g, '/'), '.history')
    },

    transformIndexHtml() {
      return [
        {
          tag: 'script',
          attrs: { type: 'module' },
          children: INSPECTOR_CLIENT,
          injectTo: 'body',
        },
      ];
    },
  };
}
