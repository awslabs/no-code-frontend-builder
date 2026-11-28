// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// The generated-project template ships WITH its lockfile.
//
// WHY THIS EXISTS: the template's package.json pins 12 direct dependencies
// exactly, but those resolve to ~130 packages; without a committed lockfile the
// other ~115 float on every new project, which is exactly the set a dependency
// scanner cannot assess (a dependency scan reported the manifest as a critical
// coverage gap). The lockfile was once stripped on purpose — the build scripts
// deleted it from the packaged template — on the theory that a macOS-generated
// lockfile should not ship to other platforms. npm lockfile v3 records every
// optional platform variant and npm rewrites registry URLs to the configured
// mirror, so neither concern applies. These tests pin that the lockfile is
// tracked, resolves only from the public registry, and is no longer deleted by
// either build script.

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { execFileSync } from 'node:child_process';

const DESKTOP_DIR = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const REPO = resolve(DESKTOP_DIR, '..');
const LOCK = 'template/frontend-template/package-lock.json';

test('the template lockfile is tracked by git', () => {
  const tracked = execFileSync('git', ['ls-files', '--error-unmatch', LOCK], { cwd: REPO, stdio: ['ignore', 'pipe', 'pipe'] })
    .toString().trim();
  assert.equal(tracked, LOCK);
});

test('every template lockfile entry resolves from the public npm registry', () => {
  const lock = JSON.parse(readFileSync(join(REPO, LOCK), 'utf8'));
  assert.equal(lock.lockfileVersion, 3, 'lockfile v3 is what records optional platform variants');
  const offenders = Object.entries(lock.packages)
    .filter(([, e]) => typeof e?.resolved === 'string' && !e.resolved.startsWith('https://registry.npmjs.org/'))
    .map(([name]) => name);
  assert.deepEqual(offenders, []);
});

test('the lockfile records optional platform variants for more than the build host', () => {
  const lock = JSON.parse(readFileSync(join(REPO, LOCK), 'utf8'));
  const platforms = new Set(
    Object.keys(lock.packages)
      .map((k) => k.match(/node_modules\/@(?:esbuild|rollup)\/(darwin|linux|win32)/)?.[1])
      .filter(Boolean),
  );
  assert.ok(platforms.has('linux') && platforms.has('win32') && platforms.has('darwin'), [...platforms].join(','));
});

test('neither build script deletes the template lockfile', () => {
  for (const script of ['build.sh', 'build-win.ps1']) {
    const src = readFileSync(join(DESKTOP_DIR, script), 'utf8');
    assert.ok(!/package-lock\.json/.test(src), `${script} still references package-lock.json`);
  }
});
