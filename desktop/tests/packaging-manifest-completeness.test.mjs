// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// Guards electron-builder's `build.files` allowlist against the actual require
// graph.
//
// WHY THIS EXISTS: `build.files` names each root .js file explicitly, so a new
// module is packaged only if someone remembers to add it. Splitting main.js
// produced backend-process.js, ipc-handlers.js, runtime-paths.js and logger.js;
// only the first three were added. logger.js is required by all three of the
// others, so the packaged app threw "Cannot find module './logger'" from
// main.js's first require and died before showing a window — while every unit
// test passed, including logger's own, because unit tests import from the
// source tree and never consult the packaging manifest.
//
// These tests walk the real require graph from the Electron entry points and
// assert that every local module it reaches is packaged.

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, existsSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const DESKTOP_DIR = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const pkg = JSON.parse(readFileSync(join(DESKTOP_DIR, 'package.json'), 'utf8'));

// Entry points Electron itself loads: `main` from package.json, plus preload
// and any script loaded into a renderer or injected as a web preference.
const ENTRY_POINTS = [pkg.main || 'main.js', 'preload.js', 'capture.js'];

/** Collect local `require('./x')` specifiers from one file. */
function localRequires(absPath) {
  const source = readFileSync(absPath, 'utf8');
  const found = new Set();
  // Matches require('./x') and require("../x"); ignores bare specifiers like
  // 'electron' and 'node:path', which come from the runtime or node_modules.
  const pattern = /require\(\s*['"](\.[^'"]*)['"]\s*\)/g;
  let match;
  while ((match = pattern.exec(source)) !== null) found.add(match[1]);
  return found;
}

/** Walk the require graph from the entry points; return reached root modules. */
function reachableLocalModules() {
  const reached = new Set();
  const queue = [...ENTRY_POINTS];
  const visited = new Set();

  while (queue.length > 0) {
    const relPath = queue.shift();
    if (visited.has(relPath)) continue;
    visited.add(relPath);

    const absPath = join(DESKTOP_DIR, relPath);
    if (!existsSync(absPath)) continue; // absence is asserted separately below

    for (const specifier of localRequires(absPath)) {
      // Resolve relative to the requiring file, then back to a desktop-relative
      // path, so './logger' from any depth lands on the same key.
      const resolvedAbs = resolve(dirname(absPath), specifier);
      const candidates = [resolvedAbs, `${resolvedAbs}.js`, join(resolvedAbs, 'index.js')];
      const target = candidates.find((candidate) => existsSync(candidate));
      if (!target) continue; // a broken require is a separate failure mode
      const key = target.slice(DESKTOP_DIR.length + 1);
      reached.add(key);
      queue.push(key);
    }
  }
  return reached;
}

test('every entry point exists on disk', () => {
  for (const entry of ENTRY_POINTS) {
    assert.ok(
      existsSync(join(DESKTOP_DIR, entry)),
      `entry point ${entry} is referenced but missing from desktop/`
    );
  }
});

test('build.files packages every module reachable from the entry points', () => {
  const packaged = new Set(pkg.build.files.filter((pattern) => pattern.endsWith('.js')));
  const missing = [...reachableLocalModules()].filter((mod) => !packaged.has(mod)).sort();

  assert.deepEqual(
    missing,
    [],
    `these modules are require()d at runtime but absent from build.files, so the ` +
      `packaged app will throw "Cannot find module" on launch: ${missing.join(', ')}. ` +
      `Add each to the build.files array in desktop/package.json.`
  );
});

test('build.files packages every entry point', () => {
  const packaged = new Set(pkg.build.files.filter((pattern) => pattern.endsWith('.js')));
  const missing = ENTRY_POINTS.filter((entry) => !packaged.has(entry)).sort();
  assert.deepEqual(missing, [], `entry points missing from build.files: ${missing.join(', ')}`);
});

test('build.files does not name a .js file that no longer exists', () => {
  // A stale entry is harmless to electron-builder but signals a rename that was
  // only half applied, which is how a missing module gets masked.
  const stale = pkg.build.files
    .filter((pattern) => pattern.endsWith('.js') && !pattern.startsWith('!'))
    .filter((pattern) => !existsSync(join(DESKTOP_DIR, pattern)))
    .sort();
  assert.deepEqual(stale, [], `build.files names missing files: ${stale.join(', ')}`);
});
