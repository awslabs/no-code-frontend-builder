// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';
import test from 'node:test';
import { pathToFileURL } from 'node:url';
import vm from 'node:vm';

const main = readFileSync(new URL('../main.js', import.meta.url), 'utf8');
const { prependBundledPathDirs } = createRequire(import.meta.url)('../runtime-paths.js');
const noop = () => {};

// Run Electron's ready callback without a real profile, process, or window.
async function startup(platform) {
  let ready;
  const files = [];
  const commands = [];
  const events = [];
  const backend = {
    startFlask: () => events.push('backend'), waitForFlask: noop,
  };
  const modules = {
    electron: {
      app: { whenReady: () => ({ then: fn => { ready = fn; } }), on: noop, getPath: () => '/documents' },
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
        loadFile() { events.push('window'); }
      },
    },
    child_process: {
      execSync: command => { commands.push(command); return 'Ubuntu'; },
      spawn: (bin, args) => { commands.push([bin, ...args].join(' ')); return { on: noop, unref: noop }; },
      spawnSync: (bin, args) => { commands.push([bin, ...args].join(' ')); return { status: 0, stdout: '' }; },
    },
    fs: new Proxy({}, { get: () => file => { files.push(file); } }),
    path: path.posix,
    url: { pathToFileURL },
    './runtime-paths': { getNodePath: () => '/bin/node', getPythonPath: () => '/bin/python', prependBundledPathDirs },
    './backend-process': { createBackendProcess: () => backend, createQuitHandler: noop },
    './builder-theme': { readBuilderThemePreference: noop, resolveBuilderTheme: noop, backgroundColorFor: noop },
    './ipc-handlers': { registerIpcHandlers: noop },
    './kiro-cli-path': {},
    './logger': { createLogger: () => ({ info: noop, debug: noop, warn: noop }) },
    './security-utils': {},
    './single-instance': { claimSingleInstance: () => true },
  };
  vm.runInNewContext(main, {
    __dirname: '/desktop', process: { platform, env: { HOME: '/home/test', PATH: '/bin' } },
    require: name => modules[name],
  });
  await ready();
  assert.deepEqual(events, ['backend', 'window']);
  return { files, commands };
}

for (const platform of ['darwin', 'linux', 'win32']) {
  test(`${platform} startup leaves Kiro's model and settings alone`, async () => {
    const { files, commands } = await startup(platform);
    assert.deepEqual(files.filter(file => file.includes('/.kiro/')), []);
    // Windows may check installed WSL features/distros, but must not start
    // a distro or invoke Kiro to inspect, set, or migrate the user's model.
    assert.deepEqual(commands, platform === 'win32' ? ['wsl.exe --status', 'wsl.exe -l -q'] : []);
  });
}
