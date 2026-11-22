// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { createRequire } from 'node:module';
import path from 'node:path';

const require = createRequire(import.meta.url);
const {
  FLASK_API_TOKEN_HEADER,
  FLASK_PORT,
  createBackendProcess,
  createQuitHandler,
} = require('../backend-process.js');

// ---------------------------------------------------------------------------
// Fakes
// ---------------------------------------------------------------------------

function fakeChild(pid = 4242) {
  const child = new EventEmitter();
  child.pid = pid;
  child.stdout = new EventEmitter();
  child.stderr = new EventEmitter();
  child.killed = [];
  child.kill = (signal) => { child.killed.push(signal); };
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

// httpGet fake driven by a queue of responses: {statusCode} answers via the
// response callback, {error} fires the request 'error' handler.
function httpGetFake(queue) {
  const calls = [];
  const httpGet = (options, cb) => {
    calls.push(options);
    const step = queue.shift() ?? { error: new Error('queue exhausted') };
    const request = {
      on(event, fn) {
        if (event === 'error' && step.error) fn(step.error);
        return request;
      },
    };
    if (step.statusCode !== undefined) cb({ statusCode: step.statusCode });
    return request;
  };
  return { calls, httpGet };
}

const noopLogBase = {
  backendDir: () => '/app/backend',
  baseDir: () => '/app',
  projectsDir: () => '/docs/No-Code Frontend Builder/projects',
  pythonPath: () => '/bundled/python/bin/python3',
  nodePath: () => '/bundled/node/bin/node',
  baseEnv: { PATH: '/usr/bin', HOME: '/home/u' },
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
    assert.ok(spawned[0].env.PATH.includes(';'), 'Windows PATH separator');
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
// waitForFlask
// ---------------------------------------------------------------------------

describe('waitForFlask', () => {
  const immediate = (fn) => fn();

  it('resolves when the health probe answers 200, sending the auth header', async () => {
    const { calls, httpGet } = httpGetFake([{ statusCode: 200 }]);
    const backend = make({ platform: 'darwin', token: 'T', httpGet, setTimeoutFn: immediate });
    await backend.waitForFlask();
    assert.equal(calls.length, 1);
    assert.deepEqual(calls[0], {
      hostname: '127.0.0.1',
      port: 5050,
      path: '/api/health',
      headers: { 'X-No-Code-Frontend-Builder-Token': 'T' },
    });
  });

  it('retries after connection errors and non-200 answers, then resolves', async () => {
    const { calls, httpGet } = httpGetFake([
      { error: new Error('ECONNREFUSED') },
      { statusCode: 503 },
      { statusCode: 200 },
    ]);
    const backend = make({ platform: 'darwin', httpGet, setTimeoutFn: immediate });
    await backend.waitForFlask();
    assert.equal(calls.length, 3);
  });

  it('rejects with diagnostics once the timeout elapses', async () => {
    let t = 0;
    const { httpGet } = httpGetFake([{ error: new Error('ECONNREFUSED') }]);
    const backend = make({
      platform: 'darwin',
      httpGet,
      setTimeoutFn: immediate,
      now: () => { const v = t; t += 20000; return v; },
      exists: () => false,
    });
    await assert.rejects(backend.waitForFlask(30000), (err) => {
      assert.ok(err.message.includes('Flask failed to start within 30 seconds'));
      assert.ok(err.message.includes('Python path: /bundled/python/bin/python3'));
      assert.ok(err.message.includes('Python exists: false'));
      assert.ok(err.message.includes('Last error: ECONNREFUSED'));
      assert.ok(err.message.includes('Port 5050 already in use'));
      return true;
    });
  });
});

// ---------------------------------------------------------------------------
// killOrphanedProcesses
// ---------------------------------------------------------------------------

describe('killOrphanedProcesses', () => {
  it('POSIX: selects only TCP listeners, never signalling Electron itself', () => {
    const first = process.pid + 1, second = process.pid + 2;
    const { calls: execCalls, execFile } = execFileRecorder({ lsof: `${first}\n${process.pid}\n${second}\n` });
    const { calls: kills, killPid } = killRecorder();
    const sleeps = [];
    const backend = make({
      platform: 'darwin', execFile, killPid, sleepSync: (ms) => sleeps.push(ms),
    });

    backend.killOrphanedProcesses();

    assert.deepEqual(execCalls[0].args, ['-nP', '-t', '-a', '-iTCP:5050', '-sTCP:LISTEN']);
    assert.equal(execCalls[0].cmd, 'lsof');
    assert.deepEqual(kills, [
      [first, 'SIGTERM'], [first, 'SIGKILL'],
      [second, 'SIGTERM'], [second, 'SIGKILL'],
    ]);
    assert.deepEqual(sleeps, [500, 500], 'grace period between SIGTERM and SIGKILL');
  });

  it('POSIX: a PID that dies after SIGTERM (SIGKILL throws) does not abort the sweep', () => {
    const { execFile } = execFileRecorder({ lsof: '123\n456\n' });
    const { calls: kills, killPid } = killRecorder(new Set([123]));
    const backend = make({ platform: 'darwin', execFile, killPid, sleepSync: () => {} });
    backend.killOrphanedProcesses();
    // 123 threw on SIGTERM already (recorder throws on every call for it);
    // the sweep must still reach 456.
    assert.ok(kills.some(([pid, sig]) => pid === 456 && sig === 'SIGTERM'));
  });

  it('POSIX: no processes on the port (lsof exits non-zero) is silent', () => {
    const { execFile } = execFileRecorder({ lsof: () => { throw new Error('exit 1'); } });
    const { calls: kills, killPid } = killRecorder();
    const backend = make({ platform: 'darwin', execFile, killPid, sleepSync: () => {} });
    backend.killOrphanedProcesses();
    assert.deepEqual(kills, []);
  });

  it('Windows: filters netstat output for the port and taskkills each unique PID', () => {
    const netstat = [
      '  Proto  Local Address          Foreign Address        State           PID',
      '  TCP    0.0.0.0:5050           0.0.0.0:0              LISTENING       888',
      '  TCP    127.0.0.1:5050         127.0.0.1:60001        ESTABLISHED     888',
      '  TCP    0.0.0.0:80             0.0.0.0:0              LISTENING       999',
      '  TCP    0.0.0.0:6000           1.2.3.4:5050           TIME_WAIT       0',
    ].join('\n');
    const { calls, execFile } = execFileRecorder({ netstat });
    const backend = make({ platform: 'win32', execFile });

    backend.killOrphanedProcesses();

    assert.deepEqual(calls[0].args, ['-ano']);
    const taskkills = calls.filter((c) => c.cmd === 'taskkill');
    // 888 deduplicated; 999 not on the port; PID 0 skipped.
    assert.deepEqual(taskkills.map((c) => c.args), [['/F', '/PID', '888']]);
  });
});

// ---------------------------------------------------------------------------
// killFlaskProcess
// ---------------------------------------------------------------------------

describe('killFlaskProcess', () => {
  it('POSIX: SIGTERMs the process group, and the deferred SIGKILL stays a no-op after nulling', () => {
    const child = fakeChild(4242);
    const { calls: kills, killPid } = killRecorder();
    const timers = [];
    const { calls: execCalls, execFile } = execFileRecorder({
      lsof: () => { throw new Error('exit 1'); },
    });
    const backend = make({
      platform: 'darwin',
      spawnProcess: () => child,
      killPid,
      execFile,
      sleepSync: () => {},
      setTimeoutFn: (fn, ms) => timers.push({ fn, ms }),
    });

    backend.startFlask();
    backend.killFlaskProcess();

    assert.deepEqual(kills, [[-4242, 'SIGTERM']], 'process group must get SIGTERM');
    assert.equal(timers.length, 1);
    assert.equal(timers[1 - 1].ms, 500);

    // main.js nulls flaskProcess before the 500ms timer fires, so the
    // deferred SIGKILL has always thrown on the null reference and been
    // swallowed. Preserve that exact behavior.
    timers[0].fn();
    assert.deepEqual(kills, [[-4242, 'SIGTERM']], 'no SIGKILL escapes after the child reference is cleared');

    // The orphan sweep safety net still runs.
    assert.ok(execCalls.some((c) => c.cmd === 'lsof'));
  });

  it('POSIX: falls back to a direct child SIGTERM when the group kill fails', () => {
    const child = fakeChild(77);
    const { killPid } = killRecorder(new Set([-77]));
    const backend = make({
      platform: 'darwin',
      spawnProcess: () => child,
      killPid,
      execFile: () => { throw new Error('exit 1'); },
      sleepSync: () => {},
      setTimeoutFn: () => {},
    });
    backend.startFlask();
    backend.killFlaskProcess();
    assert.deepEqual(child.killed, ['SIGTERM']);
  });

  it('Windows: force-kills the child process tree via taskkill argument array', () => {
    const child = fakeChild(1337);
    const { calls, execFile } = execFileRecorder({
      taskkill: '',
      netstat: () => { throw new Error('exit 1'); },
    });
    const backend = make({ platform: 'win32', spawnProcess: () => child, execFile });
    backend.startFlask();
    backend.killFlaskProcess();
    const taskkills = calls.filter((c) => c.cmd === 'taskkill');
    assert.deepEqual(taskkills[0].args, ['/F', '/T', '/PID', '1337']);
  });

  it('without a running child it still sweeps orphans', () => {
    const { calls, execFile } = execFileRecorder({ lsof: () => { throw new Error('exit 1'); } });
    const backend = make({ platform: 'darwin', execFile, killPid: () => {}, sleepSync: () => {} });
    backend.killFlaskProcess();
    assert.ok(calls.some((c) => c.cmd === 'lsof'));
  });
});

// ---------------------------------------------------------------------------
// killAllProjectDevServers
// ---------------------------------------------------------------------------

describe('killAllProjectDevServers', () => {
  it('POSIX: pkills node/vite and npm command lines via argument arrays', () => {
    const dir = '/docs/No-Code Frontend Builder/projects';
    const { calls, execFile } = execFileRecorder();
    const backend = make({ platform: 'darwin', execFile, projectsDir: () => dir });

    backend.killAllProjectDevServers();

    assert.equal(calls.length, 2);
    assert.equal(calls[0].cmd, 'pkill');
    assert.deepEqual(calls[0].args, ['-9', '-f', `node.*${dir}.*vite`],
      'a metacharacter-free path must produce the exact historical pattern');
    assert.deepEqual(calls[1].args, ['-9', '-f', `npm.*${dir}`]);
  });

  it('POSIX: escapes ERE metacharacters so paths with parentheses actually match', () => {
    const dir = '/Users/a (work)/Documents/App [test]/projects';
    const { calls, execFile } = execFileRecorder();
    const backend = make({ platform: 'darwin', execFile, projectsDir: () => dir });

    backend.killAllProjectDevServers();

    const vitePattern = calls[0].args[2];
    const npmPattern = calls[1].args[2];
    // The pattern must match a realistic vite command line for this path...
    const cmdline = `node ${dir}/proj1/node_modules/.bin/vite --port 5173`;
    assert.match(cmdline, new RegExp(vitePattern));
    assert.match(`npm ${dir}/proj1`, new RegExp(npmPattern));
    // ...and must not degenerate into matching unrelated directories.
    assert.doesNotMatch('node /Users/a XworkY/Documents/App Ztest!/projects/x/vite',
      new RegExp(vitePattern));
  });

  it('POSIX: pkill matching nothing (non-zero exit) is silent and both sweeps run', () => {
    let n = 0;
    const backend = make({
      platform: 'darwin',
      execFile: () => { n += 1; throw new Error('exit 1'); },
    });
    backend.killAllProjectDevServers();
    assert.equal(n, 2, 'the npm sweep must still run after the vite sweep fails');
  });

  it('Windows: terminates through PowerShell CIM, not wmic (removed in Windows 11 24H2)', () => {
    const dir = "C:\\Users\\O'Brien\\Documents\\No-Code Frontend Builder\\projects"
    const { calls, execFile } = execFileRecorder();
    const backend = make({ platform: 'win32', execFile, projectsDir: () => dir });

    backend.killAllProjectDevServers();

    assert.equal(calls.length, 1);
    assert.equal(calls[0].cmd, 'powershell.exe');
    assert.ok(!calls.some(c => c.cmd === 'wmic'), 'wmic is not on current Windows');
    const [noProfile, nonInteractive, flag, encoded] = calls[0].args;
    assert.deepEqual([noProfile, nonInteractive, flag], ['-NoProfile', '-NonInteractive', '-EncodedCommand']);
    const script = Buffer.from(encoded, 'base64').toString('utf16le');
    // The directory travels in the environment, never in the script text, so
    // a quote or $ in a Windows username cannot change the command.
    assert.ok(!script.includes('Documents'), 'the path is not interpolated into the script');
    assert.equal(calls[0].opts.env.NCFB_PROJECTS_DIR, dir);
    assert.match(script, /Get-CimInstance Win32_Process/);
    assert.match(script, /\$env:NCFB_PROJECTS_DIR/);
    // Windows paths are case-insensitive: match ignoring case.
    assert.match(script, /OrdinalIgnoreCase/);
    assert.match(script, /Stop-Process -Id \$_\.ProcessId -Force/);
    assert.ok(calls[0].opts.timeout > 0, 'a hung PowerShell cannot stall quitting');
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
      execFile: (command) => { events.push(command); return ''; },
      logger: recordingLogger(),
    });
    backend.startFlask();
    return { backend, events, timers, requests, responses, child };
  }

  it('awaits authenticated loopback cleanup before force-killing processes', async () => {
    const { backend, events, requests, responses, timers } = setup();
    const completion = backend.shutdown();
    assert.deepEqual(events, ['request']);
    assert.deepEqual(requests[0], {
      hostname: '127.0.0.1', port: 5050, path: '/api/projects/stop-all', method: 'POST',
      headers: { 'X-No-Code-Frontend-Builder-Token': 'private-test-token', 'Content-Length': '0' },
    });
    responses[0]();
    await completion;
    assert.deepEqual(events, ['request', 'powershell.exe', 'taskkill', 'netstat']);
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
    assert.equal(events.filter((value) => value === 'taskkill').length, 1);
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
      assert.ok(events.includes('powershell.exe'));
      assert.equal(events.filter((value) => value === 'taskkill').length, 1);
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
    const backend2 = make({ platform: 'darwin', spawnProcess: () => child2, logger: quiet, showErrorBox: () => {}, execFile: () => '' });
    backend2.startFlask();
    backend2.killFlaskProcess();
    child2.emit('exit', 1);
    assert.deepEqual(quiet.lines.at(-1), { level: 'info', text: 'Flask exited with code 1' });
  });

  it('keeps routine sweeps at debug and their recoverable failures at warn', () => {
    const logger = recordingLogger();
    const backend = make({
      platform: 'darwin',
      logger,
      execFile: (cmd) => { if (cmd === 'lsof') return '4242\n'; throw new Error('no match'); },
      killPid: () => {},
      sleepSync: () => {},
    });
    backend.killOrphanedProcesses();
    backend.killAllProjectDevServers();

    assert.deepEqual(logger.lines, [
      { level: 'debug', text: 'Checking for orphaned processes on port 5050...' },
      { level: 'info', text: 'Killing orphaned process PID 4242 on port 5050' },
      { level: 'debug', text: 'Killing all project dev servers...' },
      { level: 'debug', text: 'Project dev servers cleanup complete' },
    ]);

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
    const backend = make({ platform: 'darwin' });
    // The default logger is internal; prove it exists by exercising a debug
    // path that would throw on an undefined logger.
    assert.doesNotThrow(() => backend.killAllProjectDevServers());
  });
});
