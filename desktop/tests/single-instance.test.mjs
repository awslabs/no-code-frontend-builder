// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const { claimSingleInstance } = require('../single-instance.js');

function fakeApp(gotLock) {
  const handlers = {};
  return {
    handlers,
    requestSingleInstanceLock: () => gotLock,
    on: (event, fn) => { handlers[event] = fn; },
  };
}

function fakeWindow({ minimized = false } = {}) {
  const calls = [];
  return {
    calls,
    isDestroyed: () => false,
    isMinimized: () => minimized,
    restore: () => calls.push('restore'),
    show: () => calls.push('show'),
    focus: () => calls.push('focus'),
  };
}

describe('claimSingleInstance', () => {
  it('the second launch does not get the lock and registers nothing', () => {
    const app = fakeApp(false);
    assert.equal(claimSingleInstance(app, () => null), false);
    assert.deepEqual(Object.keys(app.handlers), []);
  });

  it('the first instance brings its window forward when launched again', () => {
    const app = fakeApp(true);
    const win = fakeWindow({ minimized: true });
    assert.equal(claimSingleInstance(app, () => win), true);
    app.handlers['second-instance']();
    assert.deepEqual(win.calls, ['restore', 'show', 'focus']);
  });

  it('a second launch before the window exists is ignored', () => {
    const app = fakeApp(true);
    claimSingleInstance(app, () => null);
    assert.doesNotThrow(() => app.handlers['second-instance']());
  });
});

// main.js needs Electron, so its wiring is checked at the source level:
// a second instance must quit before it can kill the first one's backend
// (killOrphanedProcesses frees port 5050) or its dev servers (quit handlers).
describe('main.js single-instance wiring', () => {
  const dir = path.dirname(fileURLToPath(import.meta.url));
  const main = fs.readFileSync(path.join(dir, '..', 'main.js'), 'utf8');

  it('claims the lock before app.whenReady', () => {
    const claim = main.indexOf('claimSingleInstance(app');
    assert.ok(claim > 0, 'main.js calls claimSingleInstance');
    assert.ok(claim < main.indexOf('app.whenReady()'));
  });

  it('every handler that kills processes is skipped without the lock', () => {
    for (const marker of ['app.whenReady().then(async () => {', "app.on('window-all-closed', () => {", "app.on('before-quit', (event) => {"]) {
      const at = main.indexOf(marker);
      assert.ok(at > 0, marker);
      const body = main.slice(at, at + 400);
      assert.match(body, /if \(!hasInstanceLock\) return/, `${marker} returns early without the lock`);
    }
  });

  it('window close and application quit use the same graceful shutdown', () => {
    const close = main.slice(main.indexOf("app.on('window-all-closed'"), main.indexOf("app.on('activate'"));
    assert.match(close, /if \(!mainWindowCreated\) return/);
    assert.match(close, /app\.quit\(\)/);
    assert.doesNotMatch(close, /killAllProjectDevServers|killFlaskProcess/);
    assert.match(main, /createQuitHandler\(\(\) => backend\.shutdown\(\), \(\) => app\.quit\(\)\)/);
    assert.match(main, /finishQuit\(event\)/);
  });
});
