// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const { getNodePath, getNpmPath, getPythonPath } = require('../runtime-paths.js');

const RES = path.join(path.sep, 'packaged', 'resources');
const DEV = path.join(path.sep, 'checkout', 'desktop');

// One entry per runtime: the resolver plus the exact layout main.js has
// always expected (and that build.sh / build-win.ps1 install).
const RUNTIMES = [
  {
    name: 'python',
    resolve: getPythonPath,
    packagedDir: 'python',
    devDir: 'python-standalone',
    windowsExe: 'python.exe',
    posixParts: ['bin', 'python3'],
    windowsFallback: 'python',
    posixFallback: 'python3',
  },
  {
    name: 'node',
    resolve: getNodePath,
    packagedDir: 'node',
    devDir: 'node-standalone',
    windowsExe: 'node.exe',
    posixParts: ['bin', 'node'],
    windowsFallback: 'node',
    posixFallback: 'node',
  },
  {
    name: 'npm',
    resolve: getNpmPath,
    packagedDir: 'node',
    devDir: 'node-standalone',
    windowsExe: 'npm.cmd',
    posixParts: ['bin', 'npm'],
    windowsFallback: 'npm',
    posixFallback: 'npm',
  },
];

// exists predicate that records every path probed, answering per a lookup set.
function probeRecorder(existing = new Set()) {
  const probed = [];
  const exists = (p) => {
    probed.push(p);
    return existing.has(p);
  };
  return { probed, exists };
}

for (const rt of RUNTIMES) {
  describe(`${rt.name} runtime path resolution`, () => {
    it('packaged on Windows resolves the flat resources layout', () => {
      const { probed, exists } = probeRecorder();
      const resolved = rt.resolve({
        platform: 'win32', packaged: true, resourcesRoot: RES, devRoot: DEV, exists,
      });
      assert.equal(resolved, path.join(RES, rt.packagedDir, rt.windowsExe));
      assert.deepEqual(probed, [], 'packaged resolution must not probe the filesystem');
    });

    it('packaged on macOS resolves the bin/ resources layout', () => {
      const { probed, exists } = probeRecorder();
      const resolved = rt.resolve({
        platform: 'darwin', packaged: true, resourcesRoot: RES, devRoot: DEV, exists,
      });
      assert.equal(resolved, path.join(RES, rt.packagedDir, ...rt.posixParts));
      assert.deepEqual(probed, [], 'packaged resolution must not probe the filesystem');
    });

    it('development on macOS uses the bundled standalone runtime when present', () => {
      const bundled = path.join(DEV, rt.devDir, ...rt.posixParts);
      const { exists } = probeRecorder(new Set([bundled]));
      const resolved = rt.resolve({
        platform: 'darwin', packaged: false, resourcesRoot: RES, devRoot: DEV, exists,
      });
      assert.equal(resolved, bundled);
    });

    it('development on macOS falls back to the bare PATH command when nothing exists', () => {
      const resolved = rt.resolve({
        platform: 'darwin', packaged: false, resourcesRoot: RES, devRoot: DEV, exists: () => false,
      });
      assert.equal(resolved, rt.posixFallback);
    });

    it('development on Windows uses the bundled standalone runtime when present', () => {
      const bundled = path.join(DEV, rt.devDir, rt.windowsExe);
      const { exists } = probeRecorder(new Set([bundled]));
      const resolved = rt.resolve({
        platform: 'win32', packaged: false, resourcesRoot: RES, devRoot: DEV, exists,
      });
      assert.equal(resolved, bundled);
    });

    it('development on Windows falls back to the bare PATH command when nothing exists', () => {
      const resolved = rt.resolve({
        platform: 'win32', packaged: false, resourcesRoot: RES, devRoot: DEV, exists: () => false,
      });
      assert.equal(resolved, rt.windowsFallback);
    });

    it('probes exactly one bundled candidate, in order, before falling back', () => {
      // Development resolution today tries exactly one candidate (the bundled
      // standalone executable) and then returns a bare command name. A future
      // edit that adds, removes, or reorders candidates must fail here.
      for (const [platform, candidate] of [
        ['darwin', path.join(DEV, rt.devDir, ...rt.posixParts)],
        ['win32', path.join(DEV, rt.devDir, rt.windowsExe)],
      ]) {
        const { probed, exists } = probeRecorder();
        rt.resolve({ platform, packaged: false, resourcesRoot: RES, devRoot: DEV, exists });
        assert.deepEqual(probed, [candidate],
          `${rt.name} on ${platform} must probe only the bundled candidate, first`);
      }
    });
  });
}

describe('runtime path resolution defaults and platform handling', () => {
  it('treats Linux like macOS (any non-Windows platform takes the POSIX branch)', () => {
    const bundled = path.join(DEV, 'python-standalone', 'bin', 'python3');
    const { exists } = probeRecorder(new Set([bundled]));
    assert.equal(getPythonPath({
      platform: 'linux', packaged: false, resourcesRoot: RES, devRoot: DEV, exists,
    }), bundled);
    assert.equal(getPythonPath({
      platform: 'linux', packaged: false, resourcesRoot: RES, devRoot: DEV, exists: () => false,
    }), 'python3');
  });

  it('python PATH fallback differs by platform; node and npm do not', () => {
    const opts = (platform) => ({
      platform, packaged: false, resourcesRoot: RES, devRoot: DEV, exists: () => false,
    });
    assert.equal(getPythonPath(opts('win32')), 'python');
    assert.equal(getPythonPath(opts('darwin')), 'python3');
    assert.equal(getNodePath(opts('win32')), 'node');
    assert.equal(getNodePath(opts('darwin')), 'node');
    assert.equal(getNpmPath(opts('win32')), 'npm');
    assert.equal(getNpmPath(opts('darwin')), 'npm');
  });

  it('defaults to not-packaged under plain Node', () => {
    // Outside Electron, app.isPackaged is unavailable and the default must
    // resolve as development mode: with no bundled runtime found, a bare
    // command comes back rather than a packaged resources path.
    assert.equal(getPythonPath({ platform: 'darwin', exists: () => false }), 'python3');
    assert.equal(getNodePath({ platform: 'win32', exists: () => false }), 'node');
  });

  it('defaults the development root to the desktop directory (main.js __dirname)', () => {
    const desktopDir = path.join(path.dirname(fileURLToPath(import.meta.url)), '..');
    const { probed, exists } = probeRecorder();
    getNpmPath({ platform: 'darwin', packaged: false, exists });
    assert.equal(probed.length, 1);
    assert.equal(probed[0], path.join(path.resolve(desktopDir), 'node-standalone', 'bin', 'npm'));
  });
});
