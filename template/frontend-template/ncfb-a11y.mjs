// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * No-Code Frontend Builder — Live Accessibility Score
 *
 * A Vite plugin that injects axe-core into the generated project's dev server.
 * When the parent renderer sends `ncfb:run-a11y`, the script runs axe.run()
 * against the document and posts the results back.
 *
 * The client script lives in the sibling ncfb-a11y.client.js as a real
 * JavaScript file — lint- and syntax-checkable (`node --check`) — instead of
 * a template literal. It is read once at plugin load and injected verbatim;
 * there is no interpolation into the client source.
 *
 * Only active in serve mode — vite build and ZIP export never include it.
 */

import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const A11Y_CLIENT = fs.readFileSync(
  path.join(path.dirname(fileURLToPath(import.meta.url)), 'ncfb-a11y.client.js'),
  'utf8',
)

export default function ncfbA11y() {
  return {
    name: 'ncfb-a11y',
    apply: 'serve',

    transformIndexHtml() {
      return [
        {
          tag: 'script',
          attrs: { type: 'module' },
          children: A11Y_CLIENT,
          injectTo: 'body',
        },
      ];
    },
  };
}
