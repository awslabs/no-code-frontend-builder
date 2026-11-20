// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// desktop/{web-app,backend,template,prompt,starters,legal} are build output:
// scripts/stage.sh copies them from the authoritative sources. They used to
// be committed, which meant hand-mirroring every change and a ~150-file
// "refresh" commit per build. These tests keep them generated.

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const DESKTOP = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const REPO = resolve(DESKTOP, '..');
const STAGED = ['web-app', 'backend', 'template', 'prompt', 'starters', 'legal'];

test('no staged packaging copy is tracked by git', () => {
  const tracked = execFileSync('git', ['ls-files', '--', ...STAGED.map(d => `desktop/${d}`)], { cwd: REPO, encoding: 'utf8' });
  assert.equal(tracked.trim(), '', 'staged copies must not be committed');
});

test('every staged copy is gitignored', () => {
  for (const dir of STAGED) {
    // check-ignore exits 0 when the path is ignored and 1 when it is not.
    const out = execFileSync('git', ['check-ignore', '--no-index', `desktop/${dir}/x`], { cwd: REPO, encoding: 'utf8' });
    assert.equal(out.trim(), `desktop/${dir}/x`, `${dir} is ignored`);
  }
});

test('build.sh stages through scripts/stage.sh instead of its own copy steps', () => {
  const build = readFileSync(join(DESKTOP, 'build.sh'), 'utf8');
  assert.match(build, /scripts\/stage\.sh/);
  assert.doesNotMatch(build, /cp -r dist\/\*/, 'the copy steps live in stage.sh only');
});

test('npm start stages first, so a fresh clone runs', () => {
  const pkg = JSON.parse(readFileSync(join(DESKTOP, 'package.json'), 'utf8'));
  assert.match(pkg.scripts.start, /stage/);
  assert.match(pkg.scripts.stage, /scripts\/stage\.sh/);
});

test('stage.sh copies every staged directory and nothing else needs hand-mirroring', () => {
  const stage = readFileSync(join(DESKTOP, 'scripts', 'stage.sh'), 'utf8');
  for (const needle of ['web-app', 'backend', 'copied_dirs', 'legal_files', 'backend_exclude_globs']) {
    assert.ok(stage.includes(needle), needle);
  }
});

test('stage.sh runs npm inside each package, not with --prefix', () => {
  // Under `npm run stage`, npm exports npm_config_prefix=desktop into the
  // script; `npm ci --prefix <parser>` then read desktop/package-lock.json and
  // failed ("Missing: trusted_parser@1.0.0 from lock file").
  const stage = readFileSync(join(DESKTOP, 'scripts', 'stage.sh'), 'utf8');
  assert.doesNotMatch(stage, /npm (ci|run build) --prefix/);
});

test('nothing is tracked under the repository-root scripts/', () => {
  const tracked = execFileSync('git', ['ls-files', '--', 'scripts'], { cwd: REPO, encoding: 'utf8' });
  assert.equal(tracked.trim(), '', 'nothing is tracked under the root scripts/');
});
