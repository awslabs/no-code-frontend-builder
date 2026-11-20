// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// electron-builder skips a copy source's root node_modules directory.
// Windows Node archives put npm there; POSIX archives put it under lib/.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { dirname, join, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const DESKTOP = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const { copyFiles, getFileMatchers } = require('app-builder-lib/out/fileMatcher.js');
const { build } = JSON.parse(readFileSync(join(DESKTOP, 'package.json'), 'utf8'));

function listFiles(dir) {
  return readdirSync(dir, { withFileTypes: true }).flatMap(entry => {
    const full = join(dir, entry.name);
    return entry.isDirectory()
      ? listFiles(full).map(file => `${entry.name}/${file}`)
      : [entry.name];
  });
}

for (const [layout, prefix, platformOptions] of [
  ['macOS', 'lib/node_modules', build.mac],
  ['Windows', 'node_modules', build.win],
]) {
  test(`the packaged Node runtime preserves npm and its dependencies (${layout})`, async () => {
    const project = mkdtempSync(join(tmpdir(), 'node-packaging-'));
    try {
      const source = join(project, 'node-standalone');
      const files = [
        layout === 'Windows' ? 'node.exe' : 'bin/node',
        layout === 'Windows' ? 'npm.cmd' : 'bin/npm',
        'LICENSE',
        `${prefix}/npm/.npmrc`,
        `${prefix}/npm/package.json`,
        `${prefix}/npm/LICENSE`,
        `${prefix}/npm/bin/npm-cli.js`,
        `${prefix}/npm/bin/npx-cli.js`,
        `${prefix}/npm/node_modules/semver/package.json`,
        `${prefix}/npm/node_modules/semver/LICENSE`,
        `${prefix}/corepack/package.json`,
      ];
      for (const file of files) {
        mkdirSync(dirname(join(source, file)), { recursive: true });
        writeFileSync(join(source, file), file);
      }
      const resources = join(project, 'out', 'Resources');
      const matchers = getFileMatchers(build, 'extraResources', resources, {
        customBuildOptions: platformOptions ?? {},
        globalOutDir: join(project, 'out'),
        defaultSrc: project,
        macroExpander: pattern => pattern,
      }).filter(matcher => matcher.from === source || matcher.from.startsWith(`${source}/`));
      for (const matcher of matchers) {
        assert.equal(
          relative(resources, matcher.to),
          join('node', relative(source, matcher.from)),
        );
      }
      await copyFiles(matchers, null);
      assert.deepEqual(listFiles(join(resources, 'node')).sort(), [...files].sort());
      for (const file of files) {
        assert.equal(readFileSync(join(resources, 'node', file), 'utf8'), file);
      }
    } finally {
      rmSync(project, { recursive: true, force: true });
    }
  });
}
