// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// electron-builder silently drops some file names and extensions from `files`
// (app-builder-lib fileMatcher: excludedNames includes package-lock.json,
// excludedExts includes d.ts). The template ships into every generated
// project, so each dropped template file must be restored via extraResources.
// src/vite-env.d.ts was dropped this way: generated projects had no Vite
// client types, so `tsc -b` failed on import.meta.env or asset imports.

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const DESKTOP = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const TEMPLATE = resolve(DESKTOP, '..', 'template', 'frontend-template');
const { excludedNames, excludedExts } = require('app-builder-lib/out/fileMatcher.js');

function walk(dir) {
  return readdirSync(dir, { withFileTypes: true }).flatMap(e => {
    if (e.name === 'node_modules' || e.name === 'dist') return [];
    const p = join(dir, e.name);
    return e.isDirectory() ? walk(p) : [p];
  });
}

test('every template file electron-builder would drop is restored by extraResources', () => {
  const names = new Set(excludedNames.split(','));
  const exts = excludedExts.split(',');
  const dropped = walk(TEMPLATE)
    .map(p => relative(TEMPLATE, p).split('\\').join('/'))
    .filter(rel => {
      const base = rel.split('/').pop();
      return names.has(base) || exts.some(ext => base.endsWith(`.${ext}`));
    })
    .filter(rel => !['.DS_Store'].includes(rel.split('/').pop()));
  assert.ok(dropped.includes('src/vite-env.d.ts') && dropped.includes('package-lock.json'), dropped.join(', '));

  const pkg = JSON.parse(readFileSync(join(DESKTOP, 'package.json'), 'utf8'));
  const restored = new Set(pkg.build.extraResources.map(r => r.from));
  const missing = dropped.filter(rel => !restored.has(`template/frontend-template/${rel}`));
  assert.deepEqual(missing, [], 'add these to build.extraResources');
  for (const r of pkg.build.extraResources.filter(r => r.from.startsWith('template/'))) {
    assert.equal(r.to, `app/${r.from}`, 'restored to the same path inside the app');
  }
});
