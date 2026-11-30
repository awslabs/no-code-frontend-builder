// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const {
  getNodePath, getNpmPath, getPythonPath, isBundledPathDir, prependBundledPathDirs,
} = require('../runtime-paths.js');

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

describe('bundled runtime PATH entries', () => {
  it('accepts only fully qualified POSIX directories that stay one PATH entry', () => {
    for (const dir of ['/', '/usr/bin', '/packaged/resources/node/bin', '/a b/node/bin']) {
      assert.equal(isBundledPathDir(dir, 'darwin'), true, dir);
      assert.equal(isBundledPathDir(dir, 'linux'), true, dir);
    }
    for (const dir of ['.', '', 'bin', './bin', '../bin', 'node/bin', '~/bin', '/a:b/bin', 'C:\\node']) {
      assert.equal(isBundledPathDir(dir, 'darwin'), false, JSON.stringify(dir));
      assert.equal(isBundledPathDir(dir, 'linux'), false, JSON.stringify(dir));
    }
    for (const value of [undefined, null, 42]) {
      assert.equal(isBundledPathDir(value, 'darwin'), false, String(value));
    }
  });

  it('accepts only drive-qualified or UNC Windows directories without a ;', () => {
    for (const dir of [
      'C:\\', 'C:\\Program Files\\App\\resources\\node', 'd:/app/node',
      '\\\\server\\share\\node', '\\\\?\\C:\\app\\node',
    ]) {
      assert.equal(isBundledPathDir(dir, 'win32'), true, dir);
    }
    for (const dir of [
      '.', '', 'node', '.\\node', '..\\node', 'C:node', 'C:', '\\node', '/node',
      '/packaged/resources/node', 'C:\\a;b\\node',
    ]) {
      assert.equal(isBundledPathDir(dir, 'win32'), false, JSON.stringify(dir));
    }
  });

  it('prepends absolute dirs in order with the platform delimiter, inherited PATH intact', () => {
    assert.equal(
      prependBundledPathDirs(['/r/node/bin', '/r/python/bin'], '/usr/bin:/bin', { platform: 'darwin' }),
      '/r/node/bin:/r/python/bin:/usr/bin:/bin');
    assert.equal(
      prependBundledPathDirs(['C:\\r\\node', 'C:\\r\\python'], 'C:\\Windows;C:\\Tools', { platform: 'win32' }),
      'C:\\r\\node;C:\\r\\python;C:\\Windows;C:\\Tools');
  });

  it('adds nothing for fallback dirs and returns the inherited PATH unchanged', () => {
    assert.equal(prependBundledPathDirs(['.', '.'], '/usr/bin:/bin', { platform: 'darwin' }), '/usr/bin:/bin');
    assert.equal(prependBundledPathDirs(['.', '.'], 'C:\\Windows', { platform: 'win32' }), 'C:\\Windows');
    assert.equal(prependBundledPathDirs(['', 'bin'], '/usr/bin', { platform: 'linux' }), '/usr/bin');
    assert.equal(prependBundledPathDirs([], '/usr/bin', { platform: 'darwin' }), '/usr/bin');
    assert.equal(prependBundledPathDirs(['.'], '', { platform: 'darwin' }), '');
    assert.equal(prependBundledPathDirs(['.'], undefined, { platform: 'win32' }), undefined);
  });

  it('keeps the absolute dir and drops the fallback when runtimes are mixed', () => {
    assert.equal(prependBundledPathDirs(['/r/node/bin', '.'], '/usr/bin', { platform: 'darwin' }),
      '/r/node/bin:/usr/bin');
    assert.equal(prependBundledPathDirs(['.', '/r/python/bin'], '/usr/bin', { platform: 'darwin' }),
      '/r/python/bin:/usr/bin');
    assert.equal(prependBundledPathDirs(['C:\\r\\node', '.'], 'C:\\Windows', { platform: 'win32' }),
      'C:\\r\\node;C:\\Windows');
    assert.equal(prependBundledPathDirs(['.', 'C:\\r\\python'], 'C:\\Windows', { platform: 'win32' }),
      'C:\\r\\python;C:\\Windows');
  });

  it('does not add an empty entry when the inherited PATH is missing or empty', () => {
    assert.equal(prependBundledPathDirs(['/r/node/bin'], undefined, { platform: 'darwin' }), '/r/node/bin');
    assert.equal(prependBundledPathDirs(['/r/node/bin'], '', { platform: 'darwin' }), '/r/node/bin');
    assert.equal(prependBundledPathDirs(['C:\\r\\node'], undefined, { platform: 'win32' }), 'C:\\r\\node');
  });

  it("passes the user's own inherited PATH entries through verbatim", () => {
    // Only entries this app adds are filtered; the inherited value is the user's.
    assert.equal(prependBundledPathDirs(['/r/node/bin'], '.:/usr/bin::', { platform: 'darwin' }),
      '/r/node/bin:.:/usr/bin::');
    assert.equal(prependBundledPathDirs(['.'], '.:/usr/bin::', { platform: 'darwin' }), '.:/usr/bin::');
  });

  it('source-run fallback resolvers contribute no PATH entry on either platform', () => {
    // The setupEnvironment composition (node dir, then python dir) with the
    // real resolvers when no standalone runtime exists in the checkout.
    for (const [platform, pathMod, inherited] of [
      ['darwin', path.posix, '/usr/bin:/bin'],
      ['win32', path.win32, 'C:\\Windows;C:\\Tools'],
    ]) {
      const opts = { platform, packaged: false, devRoot: DEV, exists: () => false };
      const dirs = [pathMod.dirname(getNodePath(opts)), pathMod.dirname(getPythonPath(opts))];
      assert.deepEqual(dirs, ['.', '.'], `${platform} fallbacks are bare commands`);
      assert.equal(prependBundledPathDirs(dirs, inherited, { platform }), inherited, platform);
    }
  });

  it('source-run with standalone runtimes present keeps both dirs, node first (POSIX)', () => {
    const node = path.posix.join(DEV, 'node-standalone', 'bin', 'node');
    const python = path.posix.join(DEV, 'python-standalone', 'bin', 'python3');
    const opts = { platform: 'darwin', packaged: false, devRoot: DEV, exists: (p) => p === node || p === python };
    const dirs = [path.posix.dirname(getNodePath(opts)), path.posix.dirname(getPythonPath(opts))];
    assert.equal(prependBundledPathDirs(dirs, '/usr/bin', { platform: 'darwin' }),
      `${path.posix.dirname(node)}:${path.posix.dirname(python)}:/usr/bin`);
    // npm resolves from the same bin dir as node, so node's dir first keeps
    // the bundled npm ahead of any other npm on the inherited PATH.
    assert.equal(path.posix.dirname(getNpmPath({ ...opts, exists: () => true })), path.posix.dirname(node));
  });

  it('source-run with only node bundled keeps node and leaves python to PATH (POSIX)', () => {
    const node = path.posix.join(DEV, 'node-standalone', 'bin', 'node');
    const opts = { platform: 'darwin', packaged: false, devRoot: DEV, exists: (p) => p === node };
    const dirs = [path.posix.dirname(getNodePath(opts)), path.posix.dirname(getPythonPath(opts))];
    assert.deepEqual(dirs, [path.posix.dirname(node), '.']);
    assert.equal(prependBundledPathDirs(dirs, '/usr/bin', { platform: 'darwin' }),
      `${path.posix.dirname(node)}:/usr/bin`);
  });
});
