// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import vm from 'node:vm';

// main.js checkKiroCli() on macOS and Linux, reached through the
// resolveKiroBin option main.js hands to createBackendProcess: the kiro-cli
// path the backend receives, and what is added to the main process PATH.
// main.js runs with fake modules; no process is started and no file is read.

const require = createRequire(import.meta.url);
const { prependBundledPathDirs } = require('../runtime-paths.js');
const main = readFileSync(new URL('../main.js', import.meta.url), 'utf8');
const noop = () => {};

const CWD = '/launch';
const INHERITED = '/usr/bin:/bin';
const OVERRIDE = 'NO_CODE_FRONTEND_BUILDER_KIRO_BIN';

/**
 * @param {object} setup
 * @param {object} setup.env process.env at launch
 * @param {string[]} [setup.files] paths fs.existsSync reports, as passed to it
 * @param {string|null} [setup.loginShell] the login shell's absolute answer
 * @param {string|null} [setup.which] `which kiro-cli` output, null = not found
 */
function loadMain({ platform = 'darwin', env, files = [], loginShell = null, which = null }) {
  let backendOptions;
  const existing = new Set(files);
  const proc = { platform, env: { ...env }, cwd: () => CWD };
  const modules = {
    electron: { app: { whenReady: () => ({ then: noop }), on: noop, quit: noop } },
    child_process: {
      execSync: (command) => {
        assert.equal(command, 'which kiro-cli');
        if (which === null) throw new Error('which: no kiro-cli');
        return `${which}\n`;
      },
      spawn: () => assert.fail('nothing is spawned'),
      spawnSync: () => assert.fail('nothing is spawned'),
    },
    fs: { existsSync: (p) => existing.has(p) },
    path: path.posix,
    url: { pathToFileURL },
    './runtime-paths': { getNodePath: noop, getNpmPath: noop, getPythonPath: noop, prependBundledPathDirs },
    './backend-process': {
      createBackendProcess: (options) => { backendOptions = options; return {}; },
      createQuitHandler: noop,
    },
    './builder-theme': { readBuilderThemePreference: noop, resolveBuilderTheme: noop, backgroundColorFor: noop },
    './ipc-handlers': { registerIpcHandlers: noop },
    './kiro-cli-path': {
      findKiroCliViaLoginShell: () => (loginShell ? { path: loginShell, shell: '/bin/zsh', flags: '-lc' } : null),
    },
    './logger': { createLogger: () => ({ info: noop, debug: noop, warn: noop }) },
    './security-utils': {},
    './single-instance': { claimSingleInstance: () => true },
  };
  vm.runInNewContext(main, { __dirname: '/desktop', process: proc, require: (name) => modules[name] });
  return { resolveKiroBin: () => backendOptions.resolveKiroBin(), env: proc.env };
}

function assertAbsoluteEntries(value) {
  for (const entry of value.split(':')) {
    assert.ok(path.posix.isAbsolute(entry), `PATH entry ${JSON.stringify(entry)} is absolute`);
  }
}

describe('checkKiroCli override (macOS/Linux)', () => {
  it('an absolute override is returned as given, its folder first on PATH', () => {
    const app = loadMain({
      env: { HOME: '/home/u', PATH: INHERITED, [OVERRIDE]: '/opt/kiro/bin/kiro-cli' },
      files: ['/opt/kiro/bin/kiro-cli'],
    });
    assert.equal(app.resolveKiroBin(), '/opt/kiro/bin/kiro-cli');
    assert.equal(app.env.PATH, `/opt/kiro/bin:${INHERITED}`);
  });

  for (const platform of ['darwin', 'linux']) {
    it(`${platform}: a relative override is made absolute against the launch directory`, () => {
      for (const [override, expected] of [
        ['bin/kiro-cli', '/launch/bin/kiro-cli'],
        ['./bin/kiro-cli', '/launch/bin/kiro-cli'],
        ['../tools/kiro-cli', '/tools/kiro-cli'],
        ['kiro-cli', '/launch/kiro-cli'],
        ['./kiro-cli', '/launch/kiro-cli'],
      ]) {
        const app = loadMain({
          platform, env: { HOME: '/home/u', PATH: INHERITED, [OVERRIDE]: override }, files: [override],
        });
        assert.equal(app.resolveKiroBin(), expected, override);
        assert.equal(app.env.PATH, `${path.posix.dirname(expected)}:${INHERITED}`, override);
        assertAbsoluteEntries(app.env.PATH);
      }
    });
  }

  it('a folder whose name contains ":" is not split into PATH entries', () => {
    const app = loadMain({
      env: { HOME: '/home/u', PATH: INHERITED, [OVERRIDE]: '/opt/a:b/kiro-cli' },
      files: ['/opt/a:b/kiro-cli'],
    });
    assert.equal(app.resolveKiroBin(), '/opt/a:b/kiro-cli');
    assert.equal(app.env.PATH, INHERITED);
  });

  it('adds no "undefined" entry when no PATH was inherited', () => {
    const app = loadMain({
      env: { HOME: '/home/u', [OVERRIDE]: '/opt/kiro/bin/kiro-cli' }, files: ['/opt/kiro/bin/kiro-cli'],
    });
    assert.equal(app.resolveKiroBin(), '/opt/kiro/bin/kiro-cli');
    assert.equal(app.env.PATH, '/opt/kiro/bin');
  });

  it('an override that does not exist falls through to the login shell', () => {
    const app = loadMain({
      env: { HOME: '/home/u', PATH: INHERITED, [OVERRIDE]: 'bin/kiro-cli' },
      loginShell: '/home/u/.local/bin/kiro-cli',
    });
    assert.equal(app.resolveKiroBin(), '/home/u/.local/bin/kiro-cli');
    assert.equal(app.env.PATH, `/home/u/.local/bin:${INHERITED}`);
  });
});

describe('checkKiroCli discovery without an override (macOS/Linux)', () => {
  it("the login shell's absolute answer is kept, its folder first on PATH", () => {
    const app = loadMain({ env: { HOME: '/home/u', PATH: INHERITED }, loginShell: '/opt/mise/bin/kiro-cli' });
    assert.equal(app.resolveKiroBin(), '/opt/mise/bin/kiro-cli');
    assert.equal(app.env.PATH, `/opt/mise/bin:${INHERITED}`);
  });

  it("which: a relative answer is made absolute and the user's PATH is left as it was", () => {
    for (const [answer, expected] of [
      ['./kiro-cli', '/launch/kiro-cli'],
      ['tools/kiro-cli', '/launch/tools/kiro-cli'],
      ['/usr/local/bin/kiro-cli', '/usr/local/bin/kiro-cli'],
    ]) {
      const app = loadMain({ env: { HOME: '/home/u', PATH: `.:tools:${INHERITED}` }, which: answer });
      assert.equal(app.resolveKiroBin(), expected, answer);
      assert.equal(app.env.PATH, `.:tools:${INHERITED}`, answer);
    }
  });

  it('a known install location is returned absolute, its folder first on PATH', () => {
    for (const probe of ['/opt/homebrew/bin/kiro-cli', '/home/u/.kiro/bin/kiro-cli']) {
      const app = loadMain({ env: { HOME: '/home/u', PATH: INHERITED }, files: [probe] });
      assert.equal(app.resolveKiroBin(), probe);
      assert.equal(app.env.PATH, `${path.posix.dirname(probe)}:${INHERITED}`);
    }
  });

  it('nothing found: the backend gets no path and PATH is unchanged', () => {
    const app = loadMain({ env: { HOME: '/home/u', PATH: INHERITED } });
    assert.equal(app.resolveKiroBin(), '');
    assert.equal(app.env.PATH, INHERITED);
  });
});
