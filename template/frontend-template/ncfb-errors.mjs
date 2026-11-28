// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * No-Code Frontend Builder — Runtime Error Capture
 *
 * A Vite plugin that injects a small script into the generated project's dev
 * server. It listens for uncaught errors and unhandled promise rejections and
 * posts them to the parent renderer so non-technical users can hand a crash
 * to Kiro without reading a stack trace.
 *
 * Deliberately does NOT wrap console.error: React dev-mode warnings (missing
 * keys, act(), deprecated props) are noise for this audience. React 19 routes
 * uncaught render errors through reportError → window.onerror, so component
 * crashes are still captured.
 *
 * The client script lives in the sibling ncfb-errors.client.js as a real
 * JavaScript file — lint- and syntax-checkable (`node --check`) — instead of
 * a template literal, whose extra escaping layer around this file's many
 * regexes produced real escaping bugs. It is read once at plugin load and
 * injected verbatim; there is no interpolation into the client source.
 *
 * Only active in serve mode — vite build and ZIP export never include it.
 */

import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const ERRORS_CLIENT = fs.readFileSync(
  path.join(path.dirname(fileURLToPath(import.meta.url)), 'ncfb-errors.client.js'),
  'utf8',
)

export default function ncfbErrors() {
  return {
    name: 'ncfb-errors',
    apply: 'serve',

    transformIndexHtml() {
      return [
        {
          tag: 'script',
          attrs: { type: 'module' },
          children: ERRORS_CLIENT,
          injectTo: 'head-prepend', // install handlers before app code runs
        },
      ];
    },
  };
}
