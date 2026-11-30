// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import { EventEmitter } from 'node:events';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import os from 'node:os';
import path from 'node:path';

const require = createRequire(import.meta.url);
const {
  BACKEND_GROUP_STARTED,
  BACKEND_GROUP_STOPPED,
  BACKEND_PORT_IN_USE_EXIT_CODE,
  BACKEND_READY_LINE_ENV,
  FLASK_API_TOKEN_HEADER,
  FLASK_PORT,
  createBackendProcess,
  createQuitHandler,
} = require('../backend-process.js');

const READY = 'NCFB_BACKEND_READY test-launch-1';

// ---------------------------------------------------------------------------
// Fakes
// ---------------------------------------------------------------------------

// Node emits 'close' after 'exit', once the child's pipes have ended. By
// default the fake emits it right after 'exit' (no output still in the
// pipe); with `closeOnExit: false` a test delivers late output between the
// two and emits 'close' itself.
function fakeChild(pid = 4242, { closeOnExit = true } = {}) {
  const child = new EventEmitter();
  child.pid = pid;
  child.stdout = new EventEmitter();
  child.stderr = new EventEmitter();
  child.killed = [];
  child.kill = (signal) => { child.killed.push(signal); };
  if (closeOnExit) {
    const emit = child.emit.bind(child);
    child.emit = (event, ...args) => {
      const handled = emit(event, ...args);
      if (event === 'exit') emit('close', ...args);
      return handled;
    };
  }
  return child;
}

// execFile recorder. `script` maps "<cmd> <first-arg>" or "<cmd>" to either a
// string result or a function; anything that throws simulates a non-zero exit.
function execFileRecorder(script = {}) {
  const calls = [];
  const execFile = (cmd, args, opts) => {
    calls.push({ cmd, args, opts });
    const handler = script[`${cmd} ${args[0]}`] ?? script[cmd];
    if (typeof handler === 'function') return handler(args);
    if (handler === undefined) return '';
    return handler;
  };
  return { calls, execFile };
}

function killRecorder(failFor = new Set()) {
  const calls = [];
  const killPid = (pid, signal) => {
    calls.push([pid, signal]);
    if (failFor.has(pid)) {
      const err = new Error('ESRCH');
      err.code = 'ESRCH';
      throw err;
    }
  };
  return { calls, killPid };
}

// killPid recorder for a running backend: SIGTERM or SIGKILL to the child's
// process group makes the child exit, as a real backend would (unless it is
// told to ignore SIGTERM). Every other signal is only recorded.
function exitingKillRecorder(child, { ignoreTerm = false, failFor = new Set() } = {}) {
  const calls = [];
  const killPid = (pid, signal) => {
    calls.push([pid, signal]);
    if (failFor.has(pid)) {
      const err = new Error('ESRCH');
      err.code = 'ESRCH';
      throw err;
    }
    if (pid === -child.pid && !(ignoreTerm && signal === 'SIGTERM')) {
      setImmediate(() => child.emit('exit', null));
    }
  };
  return { calls, killPid };
}

// The start time /bin/ps shows for every leader in the shared base below.
const LEADER_START = 'Mon Jan  5 09:00:00 2026';

// The backend's stdout report of a dev-server process group (local_server.py).
// A start report carries the start time /bin/ps showed for the leader when
// the backend started it (`start`; null when the backend could not read it).
function groupReport(event, pid, { prefix = READY, start = LEADER_START } = {}) {
  const identity = event === BACKEND_GROUP_STARTED && start !== null ? ` ${start}` : '';
  return `${prefix} ${event} ${pid}${identity}`;
}

function reportGroup(child, event, pid, options) {
  child.stdout.emit('data', Buffer.from(`${groupReport(event, pid, options)}\n`));
}

// A renderer request to the backend from the main frame (or another frame).
function rendererRequest(frame, url = 'http://127.0.0.1:5050/api/projects') {
  return { frame, url, requestHeaders: { Accept: 'application/json' } };
}

// httpRequest recorder: every call is a request that would carry the token.
function httpRequestRecorder() {
  const calls = [];
  const httpRequest = (options) => {
    calls.push(options);
    const request = new EventEmitter();
    request.end = () => {};
    request.destroy = () => {};
    return request;
  };
  return { calls, httpRequest };
}

// Timer recorder: timers fire only when a test calls them.
function timerRecorder() {
  const timers = [];
  return {
    timers,
    setTimeoutFn: (fn, ms) => { const timer = { fn, ms }; timers.push(timer); return timer; },
    clearTimeoutFn: (timer) => { if (timer) timer.cleared = true; },
  };
}

const noopLogBase = {
  backendDir: () => '/app/backend',
  baseDir: () => '/app',
  projectsDir: () => '/docs/No-Code Frontend Builder/projects',
  pythonPath: () => '/bundled/python/bin/python3',
  nodePath: () => '/bundled/node/bin/node',
  baseEnv: { PATH: '/usr/bin', HOME: '/home/u' },
  readyLine: READY,
  // Every reported leader is still the process it was (same start time);
  // the tests of that check model exits and reused IDs themselves.
  processStartTime: () => LEADER_START,
};

function make(overrides = {}) {
  return createBackendProcess({ ...noopLogBase, ...overrides });
}

// ---------------------------------------------------------------------------
// Constants and token
// ---------------------------------------------------------------------------

describe('backend process constants', () => {
  it('keeps the production port and token header', () => {
    assert.equal(FLASK_PORT, 5050);
    assert.equal(FLASK_API_TOKEN_HEADER, 'X-No-Code-Frontend-Builder-Token');
    const backend = make();
    assert.equal(backend.port, 5050);
    assert.equal(backend.tokenHeader, 'X-No-Code-Frontend-Builder-Token');
  });

  it('generates a fresh 32-byte base64url token per instance', () => {
    const a = make();
    const b = make();
    // 32 random bytes -> 43 base64url chars, no padding.
    assert.match(a.token, /^[A-Za-z0-9_-]{43}$/);
    assert.notEqual(a.token, b.token);
  });
});

// ---------------------------------------------------------------------------
// startFlask
// ---------------------------------------------------------------------------

describe('startFlask', () => {
  it('spawns the backend with the exact env, cwd and spawn options (POSIX)', () => {
    const spawned = [];
    const child = fakeChild();
    const backend = make({
      platform: 'darwin',
      token: 'TOKEN123',
      resolveKiroBin: () => '/usr/local/bin/kiro-cli',
      spawnProcess: (cmd, args, opts) => { spawned.push({ cmd, args, opts }); return child; },
    });

    backend.startFlask();

    assert.equal(spawned.length, 1);
    const { cmd, args, opts } = spawned[0];
    assert.equal(cmd, '/bundled/python/bin/python3');
    assert.deepEqual(args, ['app.py']);
    assert.equal(opts.cwd, '/app/backend');
    assert.deepEqual(opts.stdio, ['ignore', 'pipe', 'pipe']);
    assert.equal(opts.detached, true, 'POSIX spawn must create a process group');
    assert.equal(opts.env.FLASK_ENV, 'production');
    assert.equal(opts.env.NO_CODE_FRONTEND_BUILDER_BASE_DIR, '/app');
    assert.equal(opts.env.NO_CODE_FRONTEND_BUILDER_PROJECTS_DIR, '/docs/No-Code Frontend Builder/projects');
    assert.equal(opts.env.NO_CODE_FRONTEND_BUILDER_USE_WSL, '0');
    assert.equal(opts.env.NO_CODE_FRONTEND_BUILDER_KIRO_BIN, '/usr/local/bin/kiro-cli');
    assert.equal(opts.env.NO_CODE_FRONTEND_BUILDER_API_TOKEN, 'TOKEN123',
      'the backend must be started with the same token the request-auth hook attaches');
    assert.equal(opts.env[BACKEND_READY_LINE_ENV], READY,
      'the backend is told which line proves it is this launch\'s listener');
    assert.equal(opts.env.PATH, `${path.dirname('/bundled/node/bin/node')}:/usr/bin`);
    assert.equal(opts.env.HOME, '/home/u', 'base environment must be inherited');
    // Python must not write __pycache__ beside the bundled sources: inside a
    // signed .app that breaks the code signature after the first launch.
    assert.equal(opts.env.PYTHONDONTWRITEBYTECODE, '1');
  });

  it('the spawned token is the instance token exposed for request auth', () => {
    const spawned = [];
    const backend = make({
      platform: 'darwin',
      spawnProcess: (cmd, args, opts) => { spawned.push(opts); return fakeChild(); },
    });
    backend.startFlask();
    assert.equal(spawned[0].env.NO_CODE_FRONTEND_BUILDER_API_TOKEN, backend.token);
  });

  it('on Windows never calls resolveKiroBin and uses the ; PATH separator', () => {
    const spawned = [];
    let resolved = 0;
    const backend = make({
      platform: 'win32',
      nodePath: () => 'C:\\bundled\\node\\node.exe',
      baseEnv: { PATH: 'C:\\Windows\\System32', HOME: 'C:\\Users\\u' },
      resolveKiroBin: () => { resolved += 1; return 'C:\\kiro'; },
      spawnProcess: (cmd, args, opts) => { spawned.push(opts); return fakeChild(); },
    });
    backend.startFlask();
    assert.equal(resolved, 0,
      'kiro-cli resolution on Windows would boot the WSL VM synchronously; it must stay deferred');
    assert.equal(spawned[0].env.NO_CODE_FRONTEND_BUILDER_KIRO_BIN, '');
    assert.equal(spawned[0].env.NO_CODE_FRONTEND_BUILDER_USE_WSL, '1');
    // Python's UTF-8 mode: without it open()/read_text() default to the ANSI
    // code page (cp1252) on Windows, and UTF-8 files fail to load or save.
    assert.equal(spawned[0].env.PYTHONUTF8, '1');
    assert.equal(spawned[0].env.PYTHONDONTWRITEBYTECODE, '1');
    assert.equal(spawned[0].detached, false, 'no POSIX process group on Windows');
    assert.equal(spawned[0].env.PATH, 'C:\\bundled\\node;C:\\Windows\\System32',
      'Windows PATH separator');
  });

  describe('backend PATH', () => {
    function spawnedPath(overrides) {
      const spawned = [];
      make({
        spawnProcess: (cmd, args, opts) => { spawned.push(opts); return fakeChild(); },
        ...overrides,
      }).startFlask();
      assert.equal(spawned.length, 1);
      return spawned[0].env.PATH;
    }

    it('POSIX source run with no bundled node passes the inherited PATH through unchanged', () => {
      // The development fallback is the bare 'node', whose dirname is '.'.
      assert.equal(spawnedPath({ platform: 'darwin', nodePath: () => 'node' }), '/usr/bin');
      assert.equal(spawnedPath({ platform: 'linux', nodePath: () => 'node' }), '/usr/bin');
    });

    it('Windows source run with no bundled node passes the inherited PATH through unchanged', () => {
      assert.equal(spawnedPath({
        platform: 'win32', nodePath: () => 'node', baseEnv: { PATH: 'C:\\Windows;C:\\Tools' },
      }), 'C:\\Windows;C:\\Tools');
    });

    it('a relative node path is not put on PATH', () => {
      assert.equal(spawnedPath({ platform: 'darwin', nodePath: () => 'vendor/node/bin/node' }), '/usr/bin');
      assert.equal(spawnedPath({
        platform: 'win32', nodePath: () => 'vendor\\node\\node.exe', baseEnv: { PATH: 'C:\\Windows' },
      }), 'C:\\Windows');
      assert.equal(spawnedPath({
        platform: 'win32', nodePath: () => 'C:node.exe', baseEnv: { PATH: 'C:\\Windows' },
      }), 'C:\\Windows', 'drive-relative is relative');
    });

    it('a bundled absolute node dir goes first on both platforms', () => {
      assert.equal(spawnedPath({ platform: 'darwin' }), '/bundled/node/bin:/usr/bin');
      assert.equal(spawnedPath({
        platform: 'win32', nodePath: () => 'C:\\res\\node\\node.exe', baseEnv: { PATH: 'C:\\Windows' },
      }), 'C:\\res\\node;C:\\Windows');
    });

    it('keeps an inherited PATH that setupEnvironment already prefixed, in order', () => {
      // main.js passes process.env after setupEnvironment, so the backend PATH
      // is node dir, then the setupEnvironment prefix, then the user's PATH.
      assert.equal(spawnedPath({
        platform: 'darwin', baseEnv: { PATH: '/bundled/node/bin:/bundled/python/bin:/usr/bin' },
      }), '/bundled/node/bin:/bundled/node/bin:/bundled/python/bin:/usr/bin');
      assert.equal(spawnedPath({
        platform: 'darwin', nodePath: () => 'node', baseEnv: { PATH: '/bundled/python/bin:/usr/bin' },
      }), '/bundled/python/bin:/usr/bin', 'mixed: python bundled, node from PATH');
    });

    it('adds no empty entry or literal "undefined" when the inherited PATH is missing', () => {
      assert.equal(spawnedPath({ platform: 'darwin', baseEnv: { HOME: '/home/u' } }), '/bundled/node/bin');
      assert.equal(spawnedPath({ platform: 'darwin', baseEnv: { PATH: '' } }), '/bundled/node/bin');
      assert.equal(spawnedPath({ platform: 'darwin', nodePath: () => 'node', baseEnv: { HOME: '/home/u' } }),
        undefined, 'spawn drops an undefined env value');
    });
  });

  it('shows the Backend Error dialog when spawn fails', () => {
    const boxes = [];
    const child = fakeChild();
    const backend = make({
      platform: 'darwin',
      spawnProcess: () => child,
      showErrorBox: (title, content) => boxes.push({ title, content }),
    });
    backend.startFlask();
    child.emit('error', new Error('ENOENT'));
    assert.equal(boxes.length, 1);
    assert.equal(boxes[0].title, 'Backend Error');
    assert.ok(boxes[0].content.includes('ENOENT'));
    assert.ok(boxes[0].content.includes('/bundled/python/bin/python3'));
  });

  it('shows the Backend Crashed dialog with captured output on unexpected exit', () => {
    const boxes = [];
    const child = fakeChild();
    const backend = make({
      platform: 'darwin',
      spawnProcess: () => child,
      showErrorBox: (title, content) => boxes.push({ title, content }),
    });
    backend.startFlask();
    child.stderr.emit('data', Buffer.from('Traceback: boom'));
    child.emit('exit', 3);
    assert.equal(boxes.length, 1);
    assert.equal(boxes[0].title, 'Backend Crashed');
    assert.ok(boxes[0].content.includes('code 3'));
    assert.ok(boxes[0].content.includes('Traceback: boom'));
  });

  it('suppresses the crash dialog for clean exit, signal exit, and intentional shutdown', () => {
    const boxes = [];
    const child = fakeChild();
    const backend = make({
      platform: 'darwin',
      spawnProcess: () => child,
      execFile: () => { throw new Error('no orphans'); },
      killPid: () => {},
      setTimeoutFn: () => {},
      showErrorBox: (title) => boxes.push(title),
    });
    backend.startFlask();
    child.emit('exit', 0);     // clean exit
    child.emit('exit', null);  // killed by signal
    assert.deepEqual(boxes, []);

    backend.killFlaskProcess(); // sets the quitting flag
    child.emit('exit', 1);
    assert.deepEqual(boxes, [], 'exit after intentional shutdown must not report a crash');
  });
});

// ---------------------------------------------------------------------------
// waitForFlask: readiness comes only from this launch's own child
// ---------------------------------------------------------------------------

describe('waitForFlask', () => {
  function started(overrides = {}) {
    const child = fakeChild(4242);
    const http = httpRequestRecorder();
    const kills = killRecorder();
    const exec = execFileRecorder();
    const timer = timerRecorder();
    const boxes = [];
    const backend = make({
      platform: 'darwin',
      token: 'PRIVATE-TOKEN',
      spawnProcess: () => child,
      httpRequest: http.httpRequest,
      killPid: kills.killPid,
      execFile: exec.execFile,
      setTimeoutFn: timer.setTimeoutFn,
      clearTimeoutFn: timer.clearTimeoutFn,
      showErrorBox: (title, content) => boxes.push({ title, content }),
      ...overrides,
    });
    backend.startFlask();
    return { backend, child, http, kills, exec, timer, boxes };
  }

  it('generates a fresh readiness line per launch', () => {
    const lines = [];
    for (let i = 0; i < 2; i += 1) {
      const backend = make({
        platform: 'darwin',
        readyLine: undefined,
        spawnProcess: (cmd, args, opts) => { lines.push(opts.env[BACKEND_READY_LINE_ENV]); return fakeChild(); },
      });
      backend.startFlask();
    }
    assert.match(lines[0], /^NCFB_BACKEND_READY [0-9a-f]{32}$/);
    assert.notEqual(lines[0], lines[1]);
  });

  it('resolves on the readiness line from the child stdout, without any HTTP request', async () => {
    const { backend, child, http, timer } = started();
    const ready = backend.waitForFlask();
    child.stdout.emit('data', Buffer.from(' * Serving\n'));
    child.stdout.emit('data', Buffer.from(`${READY}\n`));
    await ready;
    assert.deepEqual(http.calls, [], 'no request reaches the port before or during readiness');
    assert.equal(timer.timers[0].cleared, true, 'the startup deadline is cancelled');
    await backend.waitForFlask(); // already ready: resolves at once
  });

  it('accepts a readiness line split across chunks and ignores look-alikes and stderr', async () => {
    const { backend, child } = started();
    let resolved = false;
    const ready = backend.waitForFlask().then(() => { resolved = true; });
    child.stderr.emit('data', Buffer.from(`${READY}\n`));
    child.stdout.emit('data', Buffer.from('NCFB_BACKEND_READY another-launch\n'));
    child.stdout.emit('data', Buffer.from(`${READY} extra\n`));
    await new Promise((done) => setImmediate(done));
    assert.equal(resolved, false, 'only the exact line on stdout counts');
    child.stdout.emit('data', Buffer.from(READY.slice(0, 10)));
    child.stdout.emit('data', Buffer.from(`${READY.slice(10)}\r\n`));
    await ready;
    assert.equal(resolved, true);
  });

  it('collision: reports the taken port and never signals or contacts the occupant', async () => {
    const { backend, child, http, kills, exec, boxes } = started();
    const ready = backend.waitForFlask();
    child.stderr.emit('data', Buffer.from('Port 5050 on 127.0.0.1 is already in use by another program.\n'));
    child.emit('exit', BACKEND_PORT_IN_USE_EXIT_CODE);
    await assert.rejects(ready, (err) => {
      assert.equal(err.title, 'Port 5050 Is in Use');
      assert.match(err.message, /Port 5050 is already in use by another program/);
      assert.match(err.message, /Quit the program that is using port 5050/);
      return true;
    });
    assert.deepEqual(boxes, [], 'the startup error is the only report, not a crash dialog too');

    // The renderer's requests would reach the occupant: they are cancelled.
    const frame = {};
    assert.equal(backend.isServing(), false);
    assert.deepEqual(backend.authorizeRendererRequest(rendererRequest(frame), frame), { cancel: true });

    // Quitting after the failed start still leaves the occupant alone.
    await backend.shutdown();
    assert.deepEqual(http.calls, [], 'zero token-bearing requests');
    assert.deepEqual(kills.calls, [], 'zero signals');
    assert.deepEqual(exec.calls, [], 'no lsof/netstat lookup and no kill commands');
  });

  it('owned child failure: rejects with its output and sends nothing to the port', async () => {
    const { backend, child, http, kills, exec, boxes } = started();
    const ready = backend.waitForFlask();
    child.stderr.emit('data', Buffer.from('Traceback: ImportError boom\n'));
    child.emit('exit', 1);
    await assert.rejects(ready, (err) => {
      assert.equal(err.title, undefined);
      assert.match(err.message, /exited before it was ready \(code 1\)/);
      assert.match(err.message, /ImportError boom/);
      return true;
    });
    assert.deepEqual(boxes, []);
    await backend.shutdown();
    assert.deepEqual(http.calls, []);
    assert.deepEqual(kills.calls, [], 'an exited child is not signalled');
    assert.deepEqual(exec.calls, []);
    await assert.rejects(backend.waitForFlask(), /exited before it was ready/);
  });

  it('spawn failure: rejects once with the spawn error instead of a second dialog', async () => {
    const { backend, child, boxes } = started();
    const ready = backend.waitForFlask();
    child.emit('error', new Error('ENOENT'));
    child.emit('exit', null);
    await assert.rejects(ready, /Failed to start backend:\n\nENOENT/);
    assert.deepEqual(boxes, []);
  });

  it('rejects with diagnostics when no readiness line arrives in time', async () => {
    const { backend, child, http, timer } = started({ exists: () => false });
    const ready = backend.waitForFlask(30000);
    child.stdout.emit('data', Buffer.from('still importing\n'));
    assert.equal(timer.timers[0].ms, 30000);
    timer.timers[0].fn();
    await assert.rejects(ready, (err) => {
      assert.ok(err.message.includes('Flask failed to start within 30 seconds'));
      assert.ok(err.message.includes('Python path: /bundled/python/bin/python3'));
      assert.ok(err.message.includes('Python exists: false'));
      assert.ok(err.message.includes('Last output: still importing'));
      return true;
    });
    assert.deepEqual(http.calls, []);
  });

  it('rejects at once when the backend was never started', async () => {
    await assert.rejects(make({ platform: 'darwin' }).waitForFlask(), /not started/);
  });
});

// ---------------------------------------------------------------------------
// Ordinary start and quit: only this launch's process group is stopped
// ---------------------------------------------------------------------------

describe('ordinary start and quit', () => {
  // A ready backend whose /stop-all succeeds; `duringCleanup` runs while the
  // request is in flight, where the real backend reports what it stopped.
  function readyBackend({ pid = 4242, platform = 'darwin', status = 200, duringCleanup = () => {}, ignoreTerm = false } = {}) {
    const child = fakeChild(pid);
    const requests = [];
    const exec = execFileRecorder();
    const kills = exitingKillRecorder(child, { ignoreTerm });
    const timer = timerRecorder();
    const backend = make({
      platform,
      token: 'PRIVATE-TOKEN',
      spawnProcess: () => child,
      execFile: exec.execFile,
      killPid: kills.killPid,
      setTimeoutFn: timer.setTimeoutFn,
      clearTimeoutFn: timer.clearTimeoutFn,
      showErrorBox: () => assert.fail('no crash dialog on an ordinary quit'),
      httpRequest: (options, callback) => {
        requests.push(options);
        const request = new EventEmitter();
        request.destroy = () => {};
        request.end = () => {
          duringCleanup(child);
          const response = new EventEmitter();
          response.statusCode = status;
          response.resume = () => {};
          callback(response);
          response.emit('end');
        };
        return request;
      },
    });
    backend.startFlask();
    child.stdout.emit('data', Buffer.from(`${READY}\n`));
    return { backend, child, requests, exec, kills, timer };
  }

  it('normal quit: cleans up through its own backend, stops its own group, then only the groups still open', async () => {
    const { backend, child, requests, exec, kills } = readyBackend({
      // The backend stops a registered project's dev server and says so.
      duringCleanup: (c) => reportGroup(c, BACKEND_GROUP_STOPPED, 7002),
    });
    await backend.waitForFlask();
    reportGroup(child, BACKEND_GROUP_STARTED, 7001);  // a build's server, not yet registered
    reportGroup(child, BACKEND_GROUP_STARTED, 7002);  // a registered project's server
    await backend.shutdown();

    assert.deepEqual(requests.map((r) => [r.hostname, r.port, r.path]), [['127.0.0.1', 5050, '/api/projects/stop-all']],
      'the token goes only to the backend that announced itself');
    assert.equal(requests[0].headers['X-No-Code-Frontend-Builder-Token'], 'PRIVATE-TOKEN');
    assert.deepEqual(exec.calls, [], 'no pkill, no lsof: no process is chosen by its command line');
    assert.deepEqual(kills.calls, [[-4242, 'SIGTERM'], [-7001, 'SIGKILL']],
      'the spawned process group, then, once its output has ended, the group it left open, and nothing else');
  });

  it('normal quit with every dev server stopped by the backend signals only its own group', async () => {
    const { backend, child, exec, kills, timer } = readyBackend({
      duringCleanup: (c) => reportGroup(c, BACKEND_GROUP_STOPPED, 7001),
    });
    reportGroup(child, BACKEND_GROUP_STARTED, 7001);
    await backend.shutdown();
    assert.deepEqual(exec.calls, []);
    assert.deepEqual(kills.calls, [[-4242, 'SIGTERM']]);
    assert.equal(timer.timers.find((t) => t.ms === 500).cleared, true,
      'the SIGKILL escalation is cancelled once the child exits');
  });

  it('a failed cleanup request still stops the groups the backend reported', async () => {
    const { backend, child, exec, kills } = readyBackend({ status: 500 });
    reportGroup(child, BACKEND_GROUP_STARTED, 7001);
    reportGroup(child, BACKEND_GROUP_STARTED, 7005);
    await backend.shutdown();
    assert.deepEqual(exec.calls, []);
    assert.deepEqual(kills.calls, [[-4242, 'SIGTERM'], [-7001, 'SIGKILL'], [-7005, 'SIGKILL']]);
  });

  it('Windows: its own tree kill ends the reported trees too; nothing else is force-killed', async () => {
    const { backend, child, exec, kills } = readyBackend({ platform: 'win32', status: 500 });
    reportGroup(child, BACKEND_GROUP_STARTED, 7001);
    await backend.shutdown();
    assert.deepEqual(exec.calls.map((c) => [c.cmd, ...c.args]), [
      ['taskkill', '/F', '/T', '/PID', '4242'],
    ], 'the backend started 7001, so 7001 is in its tree; no PowerShell or command-line sweep');
    assert.deepEqual(kills.calls, []);
  });

  it('quitting before readiness stops the starting child but sends it no request', async () => {
    const child = fakeChild(5151);
    const http = httpRequestRecorder();
    const exec = execFileRecorder();
    const kills = exitingKillRecorder(child);
    const backend = make({
      platform: 'darwin', spawnProcess: () => child, httpRequest: http.httpRequest,
      execFile: exec.execFile, killPid: kills.killPid, setTimeoutFn: () => ({}), clearTimeoutFn: () => {},
    });
    backend.startFlask();
    await backend.shutdown();
    assert.deepEqual(http.calls, []);
    assert.deepEqual(exec.calls, []);
    assert.deepEqual(kills.calls, [[-5151, 'SIGTERM']]);
  });

  it('keeps the same child through graceful shutdown and SIGKILL escalation', async () => {
    const { backend, kills, timer } = readyBackend({ ignoreTerm: true });
    let done = false;
    const completion = backend.shutdown().then(() => { done = true; });
    await new Promise((resolve) => setImmediate(resolve));
    assert.deepEqual(kills.calls, [[-4242, 'SIGTERM']]);
    assert.equal(done, false, 'quit waits for the backend to stop');
    const escalation = timer.timers.find((t) => t.ms === 500);
    escalation.fn();
    await completion;
    assert.deepEqual(kills.calls, [[-4242, 'SIGTERM'], [-4242, 'SIGKILL']],
      'the escalation reaches the child that ignored SIGTERM');
  })

  it('a child that exits within the grace period gets no SIGKILL, even from a late timer', async () => {
    const { backend, kills, timer } = readyBackend();
    await backend.shutdown();
    const escalation = timer.timers.find((t) => t.ms === 500);
    assert.equal(escalation.cleared, true);
    escalation.fn();  // fired anyway, as if the clear had raced
    assert.deepEqual(kills.calls, [[-4242, 'SIGTERM']], 'its ID may belong to another process by now');
  });

  it('keeps the readiness constants in step with the backend', () => {
    const source = readFileSync(new URL('../../backend/local_server.py', import.meta.url), 'utf8');
    assert.match(source, new RegExp(`^READY_LINE_ENV = '${BACKEND_READY_LINE_ENV}'$`, 'm'));
    assert.match(source, new RegExp(`^PORT_IN_USE_EXIT_CODE = ${BACKEND_PORT_IN_USE_EXIT_CODE}$`, 'm'));
    assert.match(source, new RegExp(`^GROUP_STARTED = '${BACKEND_GROUP_STARTED}'$`, 'm'));
    assert.match(source, new RegExp(`^GROUP_STOPPED = '${BACKEND_GROUP_STOPPED}'$`, 'm'));
    // The start time in a report is read as the shell reads it before a signal.
    assert.match(source, /\['\/bin\/ps', '-o', 'lstart=', '-p', str\(pid\)\]/);
    assert.match(source, /'LC_ALL': 'C'/);
  });
});

// ---------------------------------------------------------------------------
// killFlaskProcess
// ---------------------------------------------------------------------------

describe('killFlaskProcess', () => {
  it('POSIX: SIGTERMs the process group, then SIGKILLs that same group if it is still running', async () => {
    const child = fakeChild(4242);
    const { calls: kills, killPid } = killRecorder();
    const timers = [];
    const { calls: execCalls, execFile } = execFileRecorder();
    const backend = make({
      platform: 'darwin',
      spawnProcess: () => child,
      killPid,
      execFile,
      setTimeoutFn: (fn, ms) => { const t = { fn, ms }; timers.push(t); return t; },
      clearTimeoutFn: () => {},
    });

    backend.startFlask();
    const stopped = backend.killFlaskProcess();
    assert.equal(backend.killFlaskProcess(), stopped, 'one stop per child');

    assert.deepEqual(kills, [[-4242, 'SIGTERM']], 'process group must get SIGTERM');
    assert.equal(timers.length, 1);
    assert.equal(timers[0].ms, 500);

    timers[0].fn();
    await stopped;
    assert.deepEqual(kills, [[-4242, 'SIGTERM'], [-4242, 'SIGKILL']], 'the escalation uses the child handle it started with');

    // No sweep of other listeners on the port.
    assert.deepEqual(execCalls, []);
  });

  it('POSIX: a child that already exited is not signalled', () => {
    const child = fakeChild(4242);
    const { calls: kills, killPid } = killRecorder();
    const backend = make({ platform: 'darwin', spawnProcess: () => child, killPid, setTimeoutFn: () => {} });
    backend.startFlask();
    child.emit('exit', 0);
    backend.killFlaskProcess();
    assert.deepEqual(kills, [], 'its PID or process group may belong to another process now');
    assert.deepEqual(child.killed, []);
  });

  it('POSIX: falls back to the direct child for SIGTERM and SIGKILL when the group kill fails', async () => {
    const child = fakeChild(77);
    const { killPid } = killRecorder(new Set([-77]));
    const timers = [];
    const backend = make({
      platform: 'darwin',
      spawnProcess: () => child,
      killPid,
      execFile: () => { throw new Error('exit 1'); },
      setTimeoutFn: (fn, ms) => { const t = { fn, ms }; timers.push(t); return t; },
      clearTimeoutFn: () => {},
    });
    backend.startFlask();
    const stopped = backend.killFlaskProcess();
    assert.deepEqual(child.killed, ['SIGTERM']);
    timers[0].fn();
    await stopped;
    assert.deepEqual(child.killed, ['SIGTERM', 'SIGKILL']);
  });

  it('Windows: force-kills the child process tree via taskkill argument array', () => {
    const child = fakeChild(1337);
    const { calls, execFile } = execFileRecorder({ taskkill: '' });
    const backend = make({ platform: 'win32', spawnProcess: () => child, execFile });
    backend.startFlask();
    backend.killFlaskProcess();
    assert.deepEqual(calls.map((c) => [c.cmd, ...c.args]), [['taskkill', '/F', '/T', '/PID', '1337']],
      'only the spawned tree; no netstat sweep of the port');
  });

  it('without a running child it signals and runs nothing', () => {
    const { calls, execFile } = execFileRecorder();
    const { calls: kills, killPid } = killRecorder();
    const backend = make({ platform: 'darwin', execFile, killPid });
    backend.killFlaskProcess();
    assert.deepEqual(calls, []);
    assert.deepEqual(kills, []);
  });
});

// ---------------------------------------------------------------------------
// Dev-server groups the backend reports, a crashed backend, and the renderer
// ---------------------------------------------------------------------------

describe('dev-server groups and a crashed backend', () => {
  function serving(overrides = {}, child = fakeChild(4242)) {
    const http = httpRequestRecorder();
    const kills = killRecorder();
    const exec = execFileRecorder();
    const boxes = [];
    const backend = make({
      platform: 'darwin',
      token: 'PRIVATE-TOKEN',
      spawnProcess: () => child,
      httpRequest: http.httpRequest,
      killPid: kills.killPid,
      execFile: exec.execFile,
      setTimeoutFn: () => ({}),
      clearTimeoutFn: () => {},
      showErrorBox: (title) => boxes.push(title),
      ...overrides,
    });
    backend.startFlask();
    child.stdout.emit('data', Buffer.from(`${READY}\n`));
    return { backend, child, http, kills, exec, boxes };
  }

  it('child crash: stops the groups it reported at once and invalidates readiness', async () => {
    const { backend, child, http, kills, exec, boxes } = serving();
    await backend.waitForFlask();
    assert.equal(backend.isServing(), true);
    reportGroup(child, BACKEND_GROUP_STARTED, 7001);
    reportGroup(child, BACKEND_GROUP_STARTED, 7003);
    reportGroup(child, BACKEND_GROUP_STOPPED, 7003);

    child.emit('exit', 1);

    assert.deepEqual(boxes, ['Backend Crashed']);
    assert.deepEqual(kills.calls, [[-7001, 'SIGKILL']],
      'its dev servers are stopped at once; the backend itself is gone and is not signalled');
    assert.equal(backend.isServing(), false);
    await assert.rejects(backend.waitForFlask(), /The backend stopped \(code 1\)/);

    await backend.shutdown();
    assert.deepEqual(http.calls, [], 'no cleanup request to the port after the crash');
    assert.deepEqual(kills.calls, [[-7001, 'SIGKILL']], 'nothing is signalled twice');
    assert.deepEqual(exec.calls, []);
  });

  it('unrelated listener after exit: the renderer request is cancelled and no signal reaches it', async () => {
    const { backend, child, http, kills, exec } = serving();
    const frame = {};
    const before = backend.authorizeRendererRequest(rendererRequest(frame), frame);
    assert.equal(before.requestHeaders['X-No-Code-Frontend-Builder-Token'], 'PRIVATE-TOKEN');

    child.emit('exit', 0);
    // Another program (PID 9999) now listens on 5050; a forged report naming
    // it, on stderr or with another launch's prefix, is not this backend's.
    child.stderr.emit('data', Buffer.from(`${groupReport(BACKEND_GROUP_STARTED, 9999)}\n`));
    reportGroup(child, BACKEND_GROUP_STARTED, 9999, { prefix: 'NCFB_BACKEND_READY other-launch' });

    const after = backend.authorizeRendererRequest(rendererRequest(frame), frame);
    assert.deepEqual(after, { cancel: true }, 'neither the token nor the request reaches the new occupant');
    await backend.shutdown();
    assert.deepEqual(http.calls, []);
    assert.deepEqual(kills.calls, [], 'no signal to the listener or to the exited backend');
    assert.deepEqual(exec.calls, []);
  });

  it('a group reported after the exit is stopped once the output ends', () => {
    const { child, kills } = serving({}, fakeChild(4242, { closeOnExit: false }));
    child.emit('exit', 1);
    // stdout data can still arrive after the exit event.
    reportGroup(child, BACKEND_GROUP_STARTED, 7010);
    assert.deepEqual(kills.calls, [], 'not before the rest of the output has been read');
    child.emit('close', 1, null);
    assert.deepEqual(kills.calls, [[-7010, 'SIGKILL']]);
  });

  it('a late chunk that reports a group started and stopped signals nothing', () => {
    // The backend started and reaped a group just before it crashed, and
    // both reports arrive in one chunk after the exit event. That group's ID
    // is no longer its own, so it must not be signalled.
    const { child, kills } = serving({}, fakeChild(4242, { closeOnExit: false }));
    child.emit('exit', 1);
    child.stdout.emit('data', Buffer.from(
      `${groupReport(BACKEND_GROUP_STARTED, 7001)}\n${READY} ${BACKEND_GROUP_STOPPED} 7001\n` +
      `${groupReport(BACKEND_GROUP_STARTED, 7002)}\n`));
    child.emit('close', 1, null);
    assert.deepEqual(kills.calls, [[-7002, 'SIGKILL']], 'only the group still open is stopped');
  });

  it('crash: the dialog comes after its dev servers are stopped, with all of its output', () => {
    const events = [];
    const child = fakeChild(4242, { closeOnExit: false });
    serving({
      killPid: (pid, signal) => events.push(`kill ${pid} ${signal}`),
      showErrorBox: (title, content) => events.push(`${title}: ${content.split('\n').at(-1)}`),
    }, child);
    reportGroup(child, BACKEND_GROUP_STARTED, 7001);
    child.emit('exit', 1);
    child.stderr.emit('data', Buffer.from('last words'));
    assert.deepEqual(events, [], 'the dialog blocks the main process, so it waits for the cleanup');
    child.emit('close', 1, null);
    assert.deepEqual(events, ['kill -7001 SIGKILL', 'Backend Crashed: last words']);
  });

  it('if the output does not end, the groups are stopped 2 seconds after the exit and later reports are ignored', async () => {
    const timer = timerRecorder();
    const child = fakeChild(4242, { closeOnExit: false });
    const { backend, kills } = serving({ setTimeoutFn: timer.setTimeoutFn, clearTimeoutFn: timer.clearTimeoutFn }, child);
    reportGroup(child, BACKEND_GROUP_STARTED, 7001);
    child.emit('exit', 1);
    const fallback = timer.timers.find((t) => t.ms === 2000);
    assert.ok(fallback, 'the wait for the output is bounded');
    assert.deepEqual(kills.calls, []);
    fallback.fn();
    assert.deepEqual(kills.calls, [[-7001, 'SIGKILL']]);
    reportGroup(child, BACKEND_GROUP_STARTED, 7002);
    await backend.shutdown();  // does not wait for 'close' again
    assert.deepEqual(kills.calls, [[-7001, 'SIGKILL']]);
  });

  it('a report read after the output ended is ignored', () => {
    const { child, kills } = serving();
    child.emit('exit', 1);  // and 'close'
    reportGroup(child, BACKEND_GROUP_STARTED, 7011);
    assert.deepEqual(kills.calls, [], 'nothing can follow the end of the pipe; no ID is taken on trust');
  });

  it('accepts only well-formed reports from its own child after readiness', async () => {
    const child = fakeChild(4242);
    const kills = exitingKillRecorder(child);
    const backend = make({
      platform: 'darwin', spawnProcess: () => child, killPid: kills.killPid,
      httpRequest: () => { throw new Error('connection refused'); }, execFile: () => '',
      setTimeoutFn: () => ({}), clearTimeoutFn: () => {},
    });
    backend.startFlask();
    reportGroup(child, BACKEND_GROUP_STARTED, 6001);  // before readiness
    child.stdout.emit('data', Buffer.from(`${READY}\n`));
    for (const pid of ['0', '1', '-5', '4242', String(process.pid), '99999999999', '12ab', '7002 extra']) {
      reportGroup(child, BACKEND_GROUP_STARTED, pid);
    }
    reportGroup(child, 'group-adopted', 7003);
    child.stderr.emit('data', Buffer.from(`${groupReport(BACKEND_GROUP_STARTED, 7004)}\n`));
    child.stdout.emit('data', Buffer.from(`${READY} ${BACKEND_GROUP_STARTED} 70`));
    child.stdout.emit('data', Buffer.from(`05 ${LEADER_START}\r\n`));  // split across chunks: accepted
    await backend.shutdown();
    assert.deepEqual(kills.calls, [[-4242, 'SIGTERM'], [-7005, 'SIGKILL']]);
  });

  it('renderer requests carry the token only from the main frame while its backend serves', () => {
    const { backend } = serving();
    const mainFrame = {};
    const request = rendererRequest(mainFrame);
    const allowed = backend.authorizeRendererRequest(request, mainFrame);
    assert.deepEqual(allowed, { requestHeaders: { Accept: 'application/json', 'X-No-Code-Frontend-Builder-Token': 'PRIVATE-TOKEN' } });
    assert.deepEqual(request.requestHeaders, { Accept: 'application/json' }, 'the incoming headers are not modified');
    assert.deepEqual(backend.authorizeRendererRequest(rendererRequest({}), mainFrame),
      { requestHeaders: { Accept: 'application/json' } }, 'another frame gets no token');
    assert.deepEqual(backend.authorizeRendererRequest(rendererRequest(mainFrame, 'http://localhost:5050/api/projects'), mainFrame),
      { requestHeaders: { Accept: 'application/json' } }, 'another address gets no token');
  });

  it('renderer requests are cancelled before readiness and once shutdown has begun', async () => {
    const child = fakeChild(4242);
    const kills = exitingKillRecorder(child);
    const backend = make({
      platform: 'darwin', spawnProcess: () => child, killPid: kills.killPid,
      httpRequest: httpRequestRecorder().httpRequest, execFile: () => '',
      setTimeoutFn: () => ({}), clearTimeoutFn: () => {},
    });
    const frame = {};
    assert.deepEqual(backend.authorizeRendererRequest(rendererRequest(frame), frame), { cancel: true }, 'not started');
    backend.startFlask();
    assert.deepEqual(backend.authorizeRendererRequest(rendererRequest(frame), frame), { cancel: true }, 'not ready');
    child.stdout.emit('data', Buffer.from(`${READY}\n`));
    assert.ok(backend.authorizeRendererRequest(rendererRequest(frame), frame).requestHeaders);
    const stopped = backend.killFlaskProcess();
    assert.deepEqual(backend.authorizeRendererRequest(rendererRequest(frame), frame), { cancel: true },
      'told to stop: the port may change hands before the exit is seen');
    await stopped;
  });
});

describe('graceful shutdown', () => {
  function setup({ failure } = {}) {
    const events = [];
    const child = fakeChild();
    const timers = [];
    const requests = [];
    const responses = [];
    const backend = make({
      platform: 'win32',
      token: 'private-test-token',
      spawnProcess: () => child,
      httpRequest: (options, callback) => {
        if (failure === 'throw') throw new Error('private-test-token');
        const request = new EventEmitter();
        request.destroy = () => { events.push('destroy'); };
        request.end = () => {
          events.push('request');
          if (failure === 'connection') request.emit('error', new Error('private-test-token'));
        };
        requests.push(options);
        responses.push((status = 200, event = 'end') => {
          const response = new EventEmitter();
          response.statusCode = status;
          response.resume = () => {};
          callback(response);
          response.emit(event);
        });
        return request;
      },
      setTimeoutFn: (fn, ms) => {
        const timer = { fn, ms };
        timers.push(timer);
        return timer;
      },
      clearTimeoutFn: (timer) => { timer.cleared = true; },
      execFile: (command, args) => { events.push(command === 'taskkill' ? `taskkill ${args[3]}` : command); return ''; },
      logger: recordingLogger(),
    });
    backend.startFlask();
    child.stdout.emit('data', Buffer.from(`${READY}\n`));
    reportGroup(child, BACKEND_GROUP_STARTED, 6100);
    return { backend, events, timers, requests, responses, child };
  }

  it('awaits authenticated loopback cleanup before force-killing processes', async () => {
    const { backend, events, requests, responses, timers, child } = setup();
    const completion = backend.shutdown();
    assert.deepEqual(events, ['request']);
    assert.deepEqual(requests[0], {
      hostname: '127.0.0.1', port: 5050, path: '/api/projects/stop-all', method: 'POST',
      headers: { 'X-No-Code-Frontend-Builder-Token': 'private-test-token', 'Content-Length': '0' },
    });
    reportGroup(child, BACKEND_GROUP_STOPPED, 6100);  // stopped by the cleanup
    responses[0]();
    await completion;
    assert.deepEqual(events, ['request', 'taskkill 4242'], 'no PowerShell sweep; only its own tree');
    assert.equal(timers[0].cleared, true);
  });

  it('coalesces concurrent and subsequent shutdown calls', async () => {
    const { backend, requests, responses, events } = setup();
    const first = backend.shutdown();
    assert.equal(backend.shutdown(), first);
    responses[0]();
    await first;
    assert.equal(backend.shutdown(), first);
    assert.equal(requests.length, 1);
    assert.equal(events.filter((value) => value === 'taskkill 4242').length, 1);
    assert.equal(events.filter((value) => value === 'taskkill 6100').length, 0, 'ended with the backend\'s tree');
  });

  for (const failure of ['throw', 'connection', 'http', 'aborted', 'response-error', 'timeout']) {
    it(`falls back without hanging on ${failure}`, async () => {
      const { backend, timers, responses, events } = setup({ failure });
      const completion = backend.shutdown();
      if (failure === 'http') responses[0](500);
      if (failure === 'aborted') responses[0](200, 'aborted');
      if (failure === 'response-error') responses[0](200, 'error');
      if (failure === 'timeout') {
        assert.equal(timers[0].ms, 15000);
        timers[0].fn();
        responses[0]();
      }
      await completion;
      assert.ok(!events.includes('powershell.exe'), 'no command-line sweep');
      assert.deepEqual(events.filter((value) => value.startsWith('taskkill')), ['taskkill 4242'],
        'its own tree, which holds the tree the backend did not report stopping');
      assert.equal(timers[0].cleared, true);
    });
  }

  it('does not contact or kill another backend when none was started', async () => {
    const backend = make({
      httpRequest: () => assert.fail('must not contact an unowned backend'),
      execFile: () => assert.fail('must not kill unowned processes'),
    });
    await backend.shutdown();
  });
});

describe('quit coordination', () => {
  it('prevents exit until cleanup finishes, then permits the final quit', async () => {
    let resolve;
    let shutdowns = 0;
    let quits = 0;
    let prevented = 0;
    const event = { preventDefault: () => { prevented += 1; } };
    const handler = createQuitHandler(() => {
      shutdowns += 1;
      return new Promise((done) => { resolve = done; });
    }, () => { quits += 1; });
    handler(event);
    handler(event);
    await Promise.resolve();
    assert.equal(shutdowns, 1);
    assert.equal(prevented, 2);
    assert.equal(quits, 0);
    resolve();
    await new Promise((done) => setImmediate(done));
    assert.equal(quits, 1);
    handler(event);
    assert.equal(prevented, 2);
    assert.equal(shutdowns, 1);
  });

  it('still quits once if cleanup unexpectedly rejects', async () => {
    let quits = 0;
    const handler = createQuitHandler(() => Promise.reject(new Error('failed')), () => { quits += 1; });
    handler({ preventDefault: () => {} });
    await new Promise((done) => setImmediate(done));
    assert.equal(quits, 1);
  });
});

// ---------------------------------------------------------------------------
// Logging: injected logger, level mapping, and no token in any line
// ---------------------------------------------------------------------------

function recordingLogger() {
  const lines = [];
  const at = (level) => (...args) => lines.push({ level, text: args.map(String).join(' ') });
  return { lines, debug: at('debug'), info: at('info'), warn: at('warn'), error: at('error') };
}

describe('logging', () => {
  it('reports startup configuration at info and the PATH-free env without the token', () => {
    const logger = recordingLogger();
    const backend = make({
      platform: 'darwin',
      token: 'SECRET-TOKEN-VALUE',
      resolveKiroBin: () => '/usr/local/bin/kiro-cli',
      spawnProcess: () => fakeChild(),
      logger,
    });
    backend.startFlask();

    const info = logger.lines.filter((l) => l.level === 'info').map((l) => l.text);
    assert.deepEqual(info, [
      'Resolved kiro-cli for backend: /usr/local/bin/kiro-cli',
      '=== Starting Flask ===',
      'Python: /bundled/python/bin/python3',
      'Backend: /app/backend',
      'Base dir: /app',
      'Projects: /docs/No-Code Frontend Builder/projects',
      'Node bin: /bundled/node/bin',
    ]);
    assert.ok(!logger.lines.some((l) => l.text.includes('SECRET-TOKEN-VALUE')),
      'the per-launch API token must never reach a log line');
  });

  it('relays backend stdout at info and backend stderr at warn, text intact', () => {
    const logger = recordingLogger();
    const child = fakeChild();
    const backend = make({ platform: 'darwin', spawnProcess: () => child, logger });
    backend.startFlask();
    child.stdout.emit('data', Buffer.from('Serving on 5050\n'));
    child.stderr.emit('data', Buffer.from('127.0.0.1 - - GET /api/health 200\n'));

    assert.deepEqual(logger.lines.slice(-2), [
      { level: 'info', text: 'Flask stdout: Serving on 5050\n' },
      { level: 'warn', text: 'Flask stderr: 127.0.0.1 - - GET /api/health 200\n' },
    ]);
  });

  it('logs a spawn failure at error and an exit at error only when it is a crash', () => {
    const logger = recordingLogger();
    const child = fakeChild();
    const backend = make({ platform: 'darwin', spawnProcess: () => child, logger, showErrorBox: () => {} });
    backend.startFlask();

    child.emit('error', new Error('ENOENT'));
    assert.equal(logger.lines.at(-1).level, 'error');
    assert.match(logger.lines.at(-1).text, /^Failed to start Flask: Error: ENOENT/);

    child.emit('exit', 0);
    assert.deepEqual(logger.lines.at(-1), { level: 'info', text: 'Flask exited with code 0' });
    child.emit('exit', null);
    assert.deepEqual(logger.lines.at(-1), { level: 'info', text: 'Flask exited with code null' });
    child.emit('exit', 3);
    assert.deepEqual(logger.lines.at(-1), { level: 'error', text: 'Flask exited with code 3' });

    // After an intentional shutdown a non-zero exit is no longer a crash.
    const quiet = recordingLogger();
    const child2 = fakeChild();
    const backend2 = make({
      platform: 'darwin', spawnProcess: () => child2, logger: quiet, showErrorBox: () => {}, execFile: () => '',
      killPid: () => {}, setTimeoutFn: () => ({}), clearTimeoutFn: () => {},
    });
    backend2.startFlask();
    backend2.killFlaskProcess();
    child2.emit('exit', 1);
    assert.deepEqual(quiet.lines.at(-1), { level: 'info', text: 'Flask exited with code 1' });
  });

  it('keeps routine group cleanup at debug and recoverable kill failures at warn', () => {
    const logger = recordingLogger();
    const crashed = fakeChild(4242);
    const backend = make({
      platform: 'darwin',
      logger,
      spawnProcess: () => crashed,
      showErrorBox: () => {},
      killPid: () => { throw new Error('ESRCH'); },
    });
    backend.startFlask();
    crashed.stdout.emit('data', Buffer.from(`${READY}\n`));
    reportGroup(crashed, BACKEND_GROUP_STARTED, 7001);
    logger.lines.length = 0;
    crashed.emit('exit', 0);

    assert.deepEqual(logger.lines, [
      { level: 'info', text: 'Flask exited with code 0' },
      { level: 'debug', text: 'Stopping 1 project dev-server group(s) started by this backend' },
    ], 'a group that is already gone is not an error');

    // The recoverable-failure branch: on Windows the taskkill of the Flask
    // tree has no inner catch, so a failing execFile reaches the warn.
    const failing = recordingLogger();
    const child = fakeChild(777);
    const broken = make({
      platform: 'win32',
      logger: failing,
      spawnProcess: () => child,
      execFile: (cmd) => { if (cmd === 'taskkill') throw new Error('access denied'); return ''; },
    });
    broken.startFlask();
    failing.lines.length = 0;
    broken.killFlaskProcess();
    assert.deepEqual(failing.lines.slice(0, 2), [
      { level: 'info', text: 'Killing Flask process...' },
      { level: 'warn', text: 'Error killing Flask process: access denied' },
    ]);
    assert.deepEqual(child.killed, ['SIGKILL'], 'the fallback direct kill still runs');
  });

  it('defaults to a real logger named "backend" when none is injected', () => {
    const child = fakeChild(4242);
    const kills = [];
    const backend = make({ platform: 'darwin', spawnProcess: () => child, showErrorBox: () => {}, killPid: (...a) => kills.push(a) });
    // The default logger is internal; prove it exists by exercising a debug
    // path that would throw on an undefined logger.
    assert.doesNotThrow(() => backend.startFlask());
    child.stdout.emit('data', Buffer.from(`${READY}\n`));
    reportGroup(child, BACKEND_GROUP_STARTED, 7001);
    assert.doesNotThrow(() => child.emit('exit', 0));
    assert.deepEqual(kills, [[-7001, 'SIGKILL']]);
  });
});

// ---------------------------------------------------------------------------
// Which dev-server groups are stopped depends only on what the backend
// reported, never on how its stdout was chunked or when 'exit' arrived
// ---------------------------------------------------------------------------

describe('dev-server cleanup reads the whole report sequence first', () => {
  // After readiness the backend started two dev servers and reaped the
  // first just before it exited. Only 7002 is still running.
  const LATE = [
    `${groupReport(BACKEND_GROUP_STARTED, 7001)}\n`,
    `${groupReport(BACKEND_GROUP_STARTED, 7002)}\n`,
    `${READY} ${BACKEND_GROUP_STOPPED} 7001\n`,
  ].join('');

  // Delivers `chunks` on stdout after readiness. 'exit' comes before chunk
  // `exitAt` (after the last chunk when exitAt === chunks.length) and
  // 'close' last, as Node emits it once the child's pipes have ended.
  // Returns every signal and command, in order.
  function cleanupAfterExit(platform, chunks, exitAt) {
    const child = fakeChild(4242, { closeOnExit: false });
    const calls = [];
    const backend = make({
      platform,
      // This matrix replays every byte split. Only its signals and commands are under test.
      logger: { debug() {}, info() {}, warn() {}, error() {} },
      spawnProcess: () => child,
      killPid: (pid, signal) => { calls.push(`kill ${pid} ${signal}`); },
      execFile: (cmd, args) => { calls.push([cmd, ...args].join(' ')); return ''; },
      httpRequest: () => assert.fail('no request after the backend exits'),
      setTimeoutFn: () => ({}),
      clearTimeoutFn: () => {},
      showErrorBox: () => {},
    });
    backend.startFlask();
    child.stdout.emit('data', Buffer.from(`${READY}\n`));
    chunks.forEach((chunk, index) => {
      if (index === exitAt) child.emit('exit', 1);
      child.stdout.emit('data', Buffer.from(chunk));
    });
    if (exitAt >= chunks.length) child.emit('exit', 1);
    child.emit('close', 1, null);
    return calls;
  }

  for (const [platform, expected] of [
    ['darwin', ['kill -7002 SIGKILL']],
    ['win32', ['taskkill /F /T /PID 7002']],
  ]) {
    it(`${platform}: the same reports give the same signals however stdout is split and wherever the exit falls`, () => {
      const deliveries = [];
      for (let cut = 0; cut <= LATE.length; cut += 1) {
        const chunks = [LATE.slice(0, cut), LATE.slice(cut)];
        for (let exitAt = 0; exitAt <= chunks.length; exitAt += 1) deliveries.push({ chunks, exitAt });
      }
      const bytes = [...LATE];  // one byte per chunk
      for (let exitAt = 0; exitAt <= bytes.length; exitAt += 1) deliveries.push({ chunks: bytes, exitAt });

      assert.deepEqual(cleanupAfterExit(platform, [LATE], 1), expected, 'delivered whole, then the exit');
      const differing = deliveries
        .map(({ chunks, exitAt }) => ({ split: chunks.map((c) => c.length).join('+'), exitAt, calls: cleanupAfterExit(platform, chunks, exitAt) }))
        .filter(({ calls }) => JSON.stringify(calls) !== JSON.stringify(expected));
      assert.deepEqual(differing.slice(0, 3), [], `${differing.length} of ${deliveries.length} deliveries differ`);
    });
  }

  it('a group reported stopped only after the exit is never signalled', () => {
    const calls = cleanupAfterExit('darwin', [
      `${groupReport(BACKEND_GROUP_STARTED, 7001)}\n`,
      `${READY} ${BACKEND_GROUP_STOPPED} 7001\n`,
    ], 1);
    assert.deepEqual(calls, [], 'its leader was reaped, so its ID may belong to another process');
  });

  // A ready backend at quit with two reported groups: 7002 is a registered
  // project's server, which the cleanup request stops and reports stopped,
  // and 7001 is a build's server that the request leaves running. The
  // backend writes 7002's report before it responds, but Node may read the
  // response first. `report` says when 7002's report is read: right after
  // the response, or only after the exit.
  function quitWithReportAfterResponse(platform, report, { treeKillFails = false } = {}) {
    const child = fakeChild(4242, { closeOnExit: false });
    const calls = [];
    const stopped7002 = () => reportGroup(child, BACKEND_GROUP_STOPPED, 7002);
    let ended = false;
    const exitAndClose = () => {
      if (ended) return;
      ended = true;
      setImmediate(() => {
        child.emit('exit', null);
        if (report === 'after-exit') stopped7002();
        setImmediate(() => child.emit('close', null, 'SIGTERM'));
      });
    };
    child.kill = (signal) => { calls.push(`child.kill ${signal}`); exitAndClose(); };
    const backend = make({
      platform,
      spawnProcess: () => child,
      killPid: (pid, signal) => {
        calls.push(`kill ${pid} ${signal}`);
        if (pid === -4242) exitAndClose();
      },
      execFile: (cmd, args) => {
        calls.push([cmd, ...args].join(' '));
        if (args[3] === '4242') {
          if (treeKillFails) throw new Error('taskkill failed');
          exitAndClose();
        }
        return '';
      },
      setTimeoutFn: () => ({}),
      clearTimeoutFn: () => {},
      showErrorBox: () => assert.fail('no crash dialog on quit'),
      httpRequest: (options, callback) => {
        const request = new EventEmitter();
        request.destroy = () => {};
        request.end = () => {
          if (report === 'after-response') setImmediate(stopped7002);
          const response = new EventEmitter();
          response.statusCode = 200;
          response.resume = () => {};
          callback(response);
          response.emit('end');
        };
        return request;
      },
    });
    backend.startFlask();
    child.stdout.emit('data', Buffer.from(`${READY}\n`));
    reportGroup(child, BACKEND_GROUP_STARTED, 7001);
    reportGroup(child, BACKEND_GROUP_STARTED, 7002);
    return { backend, calls };
  }

  // Every process ID a call names; nothing outside the backend and the
  // group still running may appear.
  const namedIds = (calls) => new Set(calls.flatMap((call) => call.match(/-?\d{4}/g) ?? []).map((id) => Math.abs(Number(id))));

  for (const report of ['after-response', 'after-exit']) {
    it(`POSIX quit: a group reported stopped is never signalled, even when its report is read ${report.replace('-', ' ')}`, async () => {
      const { backend, calls } = quitWithReportAfterResponse('darwin', report);
      await backend.shutdown();
      assert.deepEqual(calls, ['kill -4242 SIGTERM', 'kill -7001 SIGKILL'],
        'the backend first; once its output has ended, only the group still running');
      assert.deepEqual(namedIds(calls), new Set([4242, 7001]), 'no unrelated ID is signalled');
    });

    it(`Windows quit: the backend's tree kill ends the reported trees; no recorded ID is force-killed after it (${report})`, async () => {
      const { backend, calls } = quitWithReportAfterResponse('win32', report);
      await backend.shutdown();
      assert.deepEqual(calls, ['taskkill /F /T /PID 4242'],
        'each reported tree was started by the backend, so it ended with that tree; its ID may be free now');
    });
  }

  it('Windows quit: when the tree kill fails, only the trees still running are force-killed, after the output ends', async () => {
    const { backend, calls } = quitWithReportAfterResponse('win32', 'after-exit', { treeKillFails: true });
    await backend.shutdown();
    assert.deepEqual(calls, ['taskkill /F /T /PID 4242', 'child.kill SIGKILL', 'taskkill /F /T /PID 7001']);
  });
});

// ---------------------------------------------------------------------------
// The same decisions with a real child process and Node's real pipes. The
// child is a small Node script standing in for the backend; IDs it reports
// are never signalled for real (the spy records them), and the only real
// signal goes to the child's own process group, created by this test.
// ---------------------------------------------------------------------------

describe('dev-server cleanup with a real child process', { skip: process.platform === 'win32' }, () => {
  function realBackend(script) {
    const calls = [];
    const stdout = [];
    const boxes = [];
    let child = null;
    let resolveDone;
    const done = new Promise((resolve) => { resolveDone = resolve; });
    const logger = {
      debug: () => {}, warn: () => {}, error: () => {},
      info: (...args) => { const text = args.map(String).join(' '); if (text.startsWith('Flask stdout: ')) stdout.push(text); },
    };
    const backend = createBackendProcess({
      ...noopLogBase,
      readyLine: undefined,  // a fresh per-launch line, as in production
      platform: process.platform,
      logger,
      spawnProcess: (_cmd, _args, opts) => {
        child = spawn(process.execPath, ['-e', script], { ...opts, cwd: os.tmpdir() });
        child.on('close', () => resolveDone());
        return child;
      },
      killPid: (pid, signal) => {
        calls.push([pid, signal]);
        if (pid === -child.pid) process.kill(pid, signal);  // this test's own child group only
      },
      execFile: () => assert.fail('no external command on POSIX'),
      httpRequest: (options, callback) => {
        const request = new EventEmitter();
        request.destroy = () => {};
        request.end = () => {
          const response = new EventEmitter();
          response.statusCode = 200;
          response.resume = () => {};
          callback(response);
          response.emit('end');
        };
        return request;
      },
      showErrorBox: (title) => boxes.push(title),
    });
    const stop = () => {
      if (child && child.exitCode === null && child.signalCode === null) {
        try { process.kill(-child.pid, 'SIGKILL'); } catch { /* already gone */ }
      }
    };
    return { backend, calls, stdout, boxes, done, stop, pid: () => child.pid };
  }

  const until = async (check, ms = 10000) => {
    const deadline = Date.now() + ms;
    while (!check()) {
      assert.ok(Date.now() < deadline, 'timed out');
      await new Promise((resolve) => setTimeout(resolve, 5));
    }
  };

  it('crash: reports written one by one just before the exit are all read before anything is signalled', async () => {
    const { backend, calls, boxes, done, stop } = realBackend(`
      const ready = process.env.${BACKEND_READY_LINE_ENV};
      const lines = [ready, ready + ' ${BACKEND_GROUP_STARTED} 7001 ${LEADER_START}', ready + ' ${BACKEND_GROUP_STARTED} 7002 ${LEADER_START}',
                     ready + ' ${BACKEND_GROUP_STOPPED} 7001'];
      let i = 0;
      (function next() {
        if (i === lines.length) { process.exitCode = 3; return; }
        process.stdout.write(lines[i++] + '\\n', () => setImmediate(next));
      })();
    `);
    try {
      backend.startFlask();
      await backend.waitForFlask(10000);
      await done;
      await until(() => boxes.length > 0);
      assert.deepEqual(calls, [[-7002, 'SIGKILL']], 'only the group still running; never 7001');
      assert.deepEqual(boxes, ['Backend Crashed'], 'reported after the cleanup');
    } finally {
      stop();
    }
  });

  it('quit: a report the backend writes while it stops still keeps its group from being signalled', async () => {
    const { backend, calls, stdout, done, stop, pid } = realBackend(`
      const ready = process.env.${BACKEND_READY_LINE_ENV};
      process.on('SIGTERM', () => process.stdout.write(ready + ' ${BACKEND_GROUP_STOPPED} 7002\\n', () => process.exit(0)));
      process.stdout.write(ready + '\\n' + ready + ' ${BACKEND_GROUP_STARTED} 7001 ${LEADER_START}\\n' + ready + ' ${BACKEND_GROUP_STARTED} 7002 ${LEADER_START}\\n');
      setInterval(() => {}, 1000);
    `);
    try {
      backend.startFlask();
      await backend.waitForFlask(10000);
      await until(() => stdout.join('').includes(`${BACKEND_GROUP_STARTED} 7002`));
      await backend.shutdown();
      await done;
      assert.deepEqual(calls, [[-pid(), 'SIGTERM'], [-7001, 'SIGKILL']]);
    } finally {
      stop();
    }
  });
});

// ---------------------------------------------------------------------------
// The output deadline bounds the wait; it is not proof of ownership. A group
// is signalled only while its leader is still the process the backend
// reported (same PID, same start time), however late its reports are read.
// ---------------------------------------------------------------------------

describe('the output deadline never stands in for the reports', () => {
  // `processes` stands for the process table: PID -> start time. The
  // backend reaps a leader (deletes it) before it writes the report.
  function backendWithGroups(path, processes, overrides = {}) {
    const child = fakeChild(4242, { closeOnExit: false });
    const kills = [];
    const timer = timerRecorder();
    const boxes = [];
    const backend = make({
      platform: 'darwin',
      spawnProcess: () => child,
      killPid: (pid, signal) => {
        kills.push([pid, signal]);
        if (pid === -4242) setImmediate(() => child.emit('exit', null));
      },
      execFile: () => assert.fail('no external command on macOS'),
      processStartTime: (pid) => processes.get(pid) ?? null,
      setTimeoutFn: timer.setTimeoutFn,
      clearTimeoutFn: timer.clearTimeoutFn,
      showErrorBox: (title) => boxes.push(title),
      // The cleanup request fails, so the groups are the shell's to stop.
      httpRequest: (options, callback) => {
        const request = new EventEmitter();
        request.destroy = () => {};
        request.end = () => {
          const response = new EventEmitter();
          response.statusCode = 500;
          response.resume = () => {};
          callback(response);
          response.emit('end');
        };
        return request;
      },
      ...overrides,
    });
    backend.startFlask();
    child.stdout.emit('data', Buffer.from(`${READY}\n`));
    // The backend's report that it started leader `pid`, with the start time
    // it read for it then: by default the one in the table now.
    const reportStarted = (pid, start = processes.get(pid) ?? null) => reportGroup(child, BACKEND_GROUP_STARTED, pid, { start });
    // The backend has exited and its output has not ended: the wait for it
    // is now bounded. A crash exits on its own; a quit is the shell's SIGTERM.
    // Resolves (once the deadline is set) to { done }, the quit still under way.
    const exitBackend = async () => {
      if (path === 'crash') {
        child.emit('exit', 1);
        return { done: null };
      }
      const done = backend.shutdown();
      while (!timer.timers.some((t) => t.ms === 2000)) await new Promise((resolve) => setImmediate(resolve));
      return { done };
    };
    const deadline = () => timer.timers.find((t) => t.ms === 2000);
    const signalled = () => kills.filter(([pid]) => pid !== -4242);
    return { backend, child, kills, boxes, exitBackend, deadline, signalled, reportStarted };
  }

  for (const path of ['crash', 'quit']) {
    it(`${path}: a stop report read just before or just after the deadline gives the same signals`, async () => {
      const decisions = {};
      for (const when of ['before', 'after']) {
        const processes = new Map([[7001, 'Mon Jan  5 09:01:00 2026'], [7002, 'Mon Jan  5 09:02:00 2026']]);
        const { child, exitBackend, deadline, signalled, reportStarted } = backendWithGroups(path, processes);
        reportStarted(7001);
        reportStarted(7002);
        processes.delete(7001);  // the backend reaps 7001's leader; its report is still in the pipe
        const { done } = await exitBackend();
        if (when === 'before') reportGroup(child, BACKEND_GROUP_STOPPED, 7001);
        deadline().fn();
        if (when === 'after') reportGroup(child, BACKEND_GROUP_STOPPED, 7001);  // still before 'close'
        child.emit('close', null, null);
        await done;
        decisions[when] = signalled();
      }
      assert.deepEqual(decisions.after, decisions.before,
        'the same reports give the same signals whichever side of the deadline one is read');
      assert.deepEqual(decisions.before, [[-7002, 'SIGKILL']], 'the live group only, never the reaped one');
    });

    it(`${path}: at the deadline a genuinely live owned group is still stopped`, async () => {
      const processes = new Map([[7002, 'Mon Jan  5 09:02:00 2026']]);
      const { exitBackend, deadline, signalled, reportStarted } = backendWithGroups(path, processes);
      reportStarted(7002);
      const { done } = await exitBackend();
      deadline().fn();
      await done;
      assert.deepEqual(signalled(), [[-7002, 'SIGKILL']], 'shutdown stays bounded and still stops it');
    });

    it(`${path}: a stale or reused ID is never signalled, at the deadline or once the output ends`, async () => {
      for (const ending of ['deadline', 'close']) {
        const processes = new Map([[7003, 'Mon Jan  5 09:03:00 2026'], [7004, 'Mon Jan  5 09:04:00 2026'],
                                   [7005, 'Mon Jan  5 09:05:00 2026']]);
        const { child, exitBackend, deadline, signalled, reportStarted } = backendWithGroups(path, processes);
        for (const pid of [7003, 7004, 7005]) reportStarted(pid);
        const { done } = await exitBackend();
        // 7003's leader exited and was reaped, and its ID went to an
        // unrelated program; 7004's is gone; 7005 is still the same process.
        processes.set(7003, 'Mon Jan  5 10:00:00 2026');
        processes.delete(7004);
        if (ending === 'deadline') deadline().fn();
        else child.emit('close', null, null);
        await done;
        assert.deepEqual(signalled(), [[-7005, 'SIGKILL']], `${ending}: only the leader still the one reported`);
      }
    });

    // The backend started leader 7001 and wrote its report; Electron reads
    // that report only after the leader exited, was reaped and its ID went
    // to another program. The report names the leader the backend started,
    // so the replacement is never taken for it.
    it(`${path}: a start report read after its leader's ID went to another process is never signalled`, async () => {
      for (const ending of ['deadline', 'close']) {
        const processes = new Map([[7001, 'Mon Jan  5 09:01:00 2026']]);
        const { child, exitBackend, deadline, signalled, reportStarted } = backendWithGroups(path, processes);
        const started = processes.get(7001);  // read by the backend when it started the leader
        const { done } = await exitBackend();
        processes.set(7001, 'Mon Jan  5 09:30:00 2026');  // the replacement
        reportStarted(7001, started);  // read only now
        if (ending === 'deadline') deadline().fn();
        else child.emit('close', null, null);
        await done;
        assert.deepEqual(signalled(), [], `${ending}: the replacement's group was signalled`);
      }
    });

    it(`${path}: a start report without its leader's start time is never signalled, and says so`, async () => {
      for (const ending of ['deadline', 'close']) {
        const processes = new Map([[7001, 'Mon Jan  5 09:01:00 2026']]);  // running
        const logger = recordingLogger();
        const { child, exitBackend, deadline, signalled, reportStarted } = backendWithGroups(path, processes, { logger });
        reportStarted(7001, null);  // the backend could not read it
        const { done } = await exitBackend();
        if (ending === 'deadline') deadline().fn();
        else child.emit('close', null, null);
        await done;
        assert.deepEqual(signalled(), [], `${ending}: a group was signalled with no proof that its leader is the one started`);
        assert.equal(logger.lines.filter(({ level, text }) => level === 'warn' && text.includes('dev-server group 7001')).length, 1,
          `${ending}: one warning names the group left alone`);
      }
    });

    it(`${path}: a start report read late for a leader that is still running is still stopped`, async () => {
      for (const ending of ['deadline', 'close']) {
        const processes = new Map([[7001, 'Mon Jan  5 09:01:00 2026']]);
        const { child, exitBackend, deadline, signalled, reportStarted } = backendWithGroups(path, processes);
        const { done } = await exitBackend();
        reportStarted(7001);  // read only now; the leader is still the one started
        if (ending === 'deadline') deadline().fn();
        else child.emit('close', null, null);
        await done;
        assert.deepEqual(signalled(), [[-7001, 'SIGKILL']], `${ending}: shutdown stays bounded and still stops it`);
      }
    });
  }

  it('Windows: with no start-time check, the deadline force-kills no recorded tree; the end of the output still does', () => {
    for (const ending of ['deadline', 'close']) {
      const child = fakeChild(4242, { closeOnExit: false });
      const timer = timerRecorder();
      const exec = execFileRecorder();
      make({
        platform: 'win32', spawnProcess: () => child, execFile: exec.execFile,
        killPid: () => assert.fail('no POSIX signal on Windows'),
        processStartTime: () => assert.fail('no ps on Windows'),
        setTimeoutFn: timer.setTimeoutFn, clearTimeoutFn: timer.clearTimeoutFn, showErrorBox: () => {},
      }).startFlask();
      child.stdout.emit('data', Buffer.from(`${READY}\n`));
      reportGroup(child, BACKEND_GROUP_STARTED, 7001);
      child.emit('exit', 1);
      if (ending === 'deadline') timer.timers.find((t) => t.ms === 2000).fn();
      else child.emit('close', 1, null);
      assert.deepEqual(exec.calls.map((c) => [c.cmd, ...c.args].join(' ')),
        ending === 'deadline' ? [] : ['taskkill /F /T /PID 7001'], ending);
    }
  });

  it('normal pipe closure: the whole report sequence decides, with no deadline', () => {
    const processes = new Map([[7001, 'Mon Jan  5 09:01:00 2026'], [7002, 'Mon Jan  5 09:02:00 2026']]);
    const { child, boxes, deadline, signalled, reportStarted } = backendWithGroups('crash', processes);
    reportStarted(7001);
    reportStarted(7002);
    processes.delete(7001);
    child.emit('exit', 1);
    reportGroup(child, BACKEND_GROUP_STOPPED, 7001);
    child.emit('close', 1, null);
    assert.deepEqual(signalled(), [[-7002, 'SIGKILL']]);
    assert.equal(deadline().cleared, true, 'the deadline is cancelled once the output ends');
    assert.deepEqual(boxes, ['Backend Crashed']);
  });
});

// The same with real processes and the real start-time check (/bin/ps). The
// backend stand-in starts a live dev-server group and one it then reaps,
// keeps its stdout open through a third process, and crashes. Signals are
// forwarded only to the live group this test created.
describe('the output deadline with real processes', { skip: process.platform === 'win32' }, () => {
  const STAND_IN = `
    const { execFileSync, spawn } = require('child_process');
    const ready = process.env.${BACKEND_READY_LINE_ENV};
    const say = (line) => process.stdout.write(line + '\\n');
    // As the backend does: each leader's start time, read right after it is
    // started, with the command and locale the shell compares against.
    const started = (pid) => execFileSync('/bin/ps', ['-o', 'lstart=', '-p', String(pid)],
      { encoding: 'utf8', env: { ...process.env, LC_ALL: 'C' }, stdio: ['ignore', 'pipe', 'ignore'] }).trim();
    const dev = spawn('/bin/sleep', ['30'], { detached: true, stdio: 'ignore' });
    const reaped = spawn('/bin/sleep', ['30'], { detached: true, stdio: 'ignore' });
    // Holds this backend's stdout open after it exits, so 'close' never comes.
    const holder = spawn('/bin/sleep', ['30'], { detached: true, stdio: ['ignore', 'inherit', 'ignore'] });
    say(ready);
    say('pids ' + dev.pid + ' ' + reaped.pid + ' ' + holder.pid);
    say(ready + ' ${BACKEND_GROUP_STARTED} ' + dev.pid + ' ' + started(dev.pid));
    say(ready + ' ${BACKEND_GROUP_STARTED} ' + reaped.pid + ' ' + started(reaped.pid));
    setTimeout(() => {
      reaped.on('exit', () => setTimeout(() => process.exit(3), 50));
      reaped.kill('SIGKILL');  // reaped by this process; no stop report follows
    }, 500);
  `;

  const psField = (pid, field) => {
    try {
      return execFileSync('/bin/ps', ['-o', `${field}=`, '-p', String(pid)], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] }).trim();
    } catch (error) {
      if (error.status === 1 && !error.stderr.trim()) return null;  // no matching PID
      throw error;
    }
  };
  const startTime = (pid) => psField(pid, 'lstart');
  const hasExited = (pid) => {
    const state = psField(pid, 'stat');
    // A container's PID 1 need not reap an orphan. A zombie has exited even though ps still lists it.
    return state === null || state.startsWith('Z');
  };
  const until = async (check, ms = 10000) => {
    const deadline = Date.now() + ms;
    while (!check()) {
      assert.ok(Date.now() < deadline, 'timed out');
      await new Promise((resolve) => setTimeout(resolve, 20));
    }
  };

  it('crash with the output held open: the live group is stopped at the deadline, the reaped one is not signalled', async () => {
    const calls = [];
    const boxes = [];
    let child = null;
    let pids = null;
    const starts = {};
    const logger = {
      debug: () => {}, warn: () => {}, error: () => {},
      info: (...args) => {
        const match = /pids (\d+) (\d+) (\d+)/.exec(args.map(String).join(' '));
        if (match && !pids) {
          pids = { dev: Number(match[1]), reaped: Number(match[2]), holder: Number(match[3]) };
          for (const [name, pid] of Object.entries(pids)) starts[name] = startTime(pid);
        }
      },
    };
    const backend = createBackendProcess({
      ...noopLogBase,
      readyLine: undefined,
      processStartTime: undefined,  // the real check
      platform: process.platform,
      logger,
      spawnProcess: (_cmd, _args, opts) => {
        child = spawn(process.execPath, ['-e', STAND_IN], { ...opts, cwd: os.tmpdir() });
        return child;
      },
      killPid: (pid, signal) => {
        calls.push([pid, signal]);
        if (pid === -child.pid || (pids && pid === -pids.dev)) process.kill(pid, signal);  // this test's own groups only
      },
      execFile: () => assert.fail('no external command through execFile on POSIX'),
      httpRequest: () => assert.fail('no request after a crash'),
      showErrorBox: (title) => boxes.push(title),
    });
    const stopOwn = (name) => {
      // Only a process this test started, still the same one.
      if (pids && starts[name] && startTime(pids[name]) === starts[name]) {
        try { process.kill(-pids[name], 'SIGKILL'); } catch { /* gone */ }
      }
    };
    try {
      backend.startFlask();
      await backend.waitForFlask(10000);
      await until(() => pids !== null);
      assert.ok(starts.dev && starts.reaped && starts.holder, 'all three were running');
      await until(() => boxes.length > 0, 10000);  // settled at the 2-second deadline
      assert.deepEqual(boxes, ['Backend Crashed']);
      assert.equal(startTime(pids.holder), starts.holder, "the output was still held open: 'close' did not decide");
      assert.equal(hasExited(pids.holder), false, 'the process holding stdout must still be alive');
      assert.deepEqual(calls.filter(([pid]) => pid === -pids.reaped), [], 'the reaped leader\'s ID was signalled');
      assert.deepEqual(calls.filter(([pid]) => pid === -pids.dev), [[-pids.dev, 'SIGKILL']]);
      await until(() => hasExited(pids.dev), 5000);
    } finally {
      stopOwn('dev');
      stopOwn('holder');
      if (child && child.exitCode === null && child.signalCode === null) {
        try { process.kill(-child.pid, 'SIGKILL'); } catch { /* gone */ }
      }
    }
  });
});
