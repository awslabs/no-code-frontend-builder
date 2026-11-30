// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import vm from 'node:vm';

// main.js setupEnvironment(): which runtime directories reach the main
// process PATH (and so the backend it starts), run through Electron's ready
// callback with fake modules, as in startup-model.test.mjs. No window,
// process, profile, or network is touched.

const require = createRequire(import.meta.url);
const runtimePaths = require('../runtime-paths.js');
const main = readFileSync(new URL('../main.js', import.meta.url), 'utf8');
const noop = () => {};

const POSIX_PATH = '/usr/bin:/bin';
const WINDOWS_PATH = 'C:\\Windows\\System32;C:\\Tools';

// The source-run defaults: no standalone runtime in the checkout, so the real
// resolvers return bare command names ('node', 'python3' / 'python').
function fallback(platform) {
  const opts = { platform, packaged: false, exists: () => false };
  return { node: runtimePaths.getNodePath(opts), python: runtimePaths.getPythonPath(opts) };
}

// Runs main.js's ready callback and returns PATH as the backend saw it.
async function startupPath(platform, { node, python, inheritedPath }) {
  let ready;
  let pathAtBackendStart = 'not started';
  const env = { HOME: '/home/test' };
  if (inheritedPath !== undefined) env.PATH = inheritedPath;
  const proc = { platform, env };
  const backend = {
    startFlask: () => { pathAtBackendStart = proc.env.PATH; },
    waitForFlask: noop,
  };
  const modules = {
    electron: {
      app: { whenReady: () => ({ then: (fn) => { ready = fn; } }), on: noop, getPath: () => '/documents' },
      session: { defaultSession: {
        setPermissionRequestHandler: noop, setPermissionCheckHandler: noop,
        setDisplayMediaRequestHandler: noop, webRequest: { onBeforeSendHeaders: noop },
      } },
      Menu: { buildFromTemplate: noop, setApplicationMenu: noop },
      nativeTheme: {},
      BrowserWindow: class {
        webContents = { on: noop, setWindowOpenHandler: noop };
        on() {}
        maximize() {}
        loadFile() {}
      },
    },
    child_process: {
      execSync: () => 'Ubuntu',
      spawn: () => ({ on: noop, unref: noop }),
      spawnSync: () => ({ status: 0, stdout: '' }),
    },
    fs: new Proxy({}, { get: () => noop }),
    // The host path module of the simulated platform, as in production.
    path: platform === 'win32' ? path.win32 : path.posix,
    url: { pathToFileURL },
    './runtime-paths': {
      getNodePath: () => node,
      getNpmPath: noop,
      getPythonPath: () => python,
      prependBundledPathDirs: runtimePaths.prependBundledPathDirs,
    },
    './backend-process': { createBackendProcess: () => backend, createQuitHandler: noop },
    './builder-theme': { readBuilderThemePreference: noop, resolveBuilderTheme: noop, backgroundColorFor: noop },
    './ipc-handlers': { registerIpcHandlers: noop },
    './kiro-cli-path': {},
    './logger': { createLogger: () => ({ info: noop, debug: noop, warn: noop }) },
    './security-utils': {},
    './single-instance': { claimSingleInstance: () => true },
  };
  vm.runInNewContext(main, {
    __dirname: platform === 'win32' ? 'C:\\desktop' : '/desktop',
    process: proc,
    require: (name) => modules[name],
  });
  await ready();
  assert.equal(proc.env.PATH, pathAtBackendStart, 'PATH is settled before the backend starts');
  return proc.env.PATH;
}

const entries = (value, delimiter) => (value === undefined ? [] : value.split(delimiter));

describe('setupEnvironment PATH (source run, no bundled runtimes)', () => {
  for (const platform of ['darwin', 'linux']) {
    it(`${platform}: leaves the inherited PATH exactly as it was`, async () => {
      const result = await startupPath(platform, { ...fallback(platform), inheritedPath: POSIX_PATH });
      assert.equal(result, POSIX_PATH);
      assert.ok(!entries(result, ':').includes('.'), 'no current-directory entry');
      assert.ok(!entries(result, ':').includes(''), 'no empty entry');
    });
  }

  it('win32: leaves the inherited PATH exactly as it was', async () => {
    const result = await startupPath('win32', { ...fallback('win32'), inheritedPath: WINDOWS_PATH });
    assert.equal(result, WINDOWS_PATH);
    assert.ok(!entries(result, ';').includes('.'), 'no current-directory entry');
  });

  it('does not create PATH, or a literal "undefined" entry, when none was inherited', async () => {
    assert.equal(await startupPath('darwin', { ...fallback('darwin'), inheritedPath: undefined }), undefined);
    assert.equal(await startupPath('win32', { ...fallback('win32'), inheritedPath: undefined }), undefined);
  });

  it('does not prepend a relative runtime directory', async () => {
    assert.equal(await startupPath('darwin', {
      node: 'vendor/node/bin/node', python: './python3', inheritedPath: POSIX_PATH,
    }), POSIX_PATH);
    assert.equal(await startupPath('win32', {
      node: 'vendor\\node\\node.exe', python: 'C:python.exe', inheritedPath: WINDOWS_PATH,
    }), WINDOWS_PATH);
  });
});

describe('setupEnvironment PATH (bundled runtimes)', () => {
  it('POSIX: node dir, then python dir, then the inherited PATH', async () => {
    assert.equal(await startupPath('darwin', {
      node: '/res/node/bin/node', python: '/res/python/bin/python3', inheritedPath: POSIX_PATH,
    }), `/res/node/bin:/res/python/bin:${POSIX_PATH}`);
  });

  it('win32: node dir, then python dir, then the inherited PATH, ; separated', async () => {
    assert.equal(await startupPath('win32', {
      node: 'C:\\res\\node\\node.exe', python: 'C:\\res\\python\\python.exe', inheritedPath: WINDOWS_PATH,
    }), `C:\\res\\node;C:\\res\\python;${WINDOWS_PATH}`);
  });

  it('mixed: keeps the absolute runtime dir and drops the fallback, on both platforms', async () => {
    assert.equal(await startupPath('darwin', {
      node: '/res/node/bin/node', python: fallback('darwin').python, inheritedPath: POSIX_PATH,
    }), `/res/node/bin:${POSIX_PATH}`);
    assert.equal(await startupPath('darwin', {
      node: fallback('darwin').node, python: '/res/python/bin/python3', inheritedPath: POSIX_PATH,
    }), `/res/python/bin:${POSIX_PATH}`);
    assert.equal(await startupPath('win32', {
      node: 'C:\\res\\node\\node.exe', python: fallback('win32').python, inheritedPath: WINDOWS_PATH,
    }), `C:\\res\\node;${WINDOWS_PATH}`);
    assert.equal(await startupPath('win32', {
      node: fallback('win32').node, python: 'C:\\res\\python\\python.exe', inheritedPath: WINDOWS_PATH,
    }), `C:\\res\\python;${WINDOWS_PATH}`);
  });

  it('adds no trailing empty entry when the inherited PATH is empty', async () => {
    assert.equal(await startupPath('darwin', {
      node: '/res/node/bin/node', python: '/res/python/bin/python3', inheritedPath: '',
    }), '/res/node/bin:/res/python/bin');
  });
});
