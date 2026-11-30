// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

const { spawn, execFileSync } = require('child_process');
const crypto = require('crypto');
const fs = require('fs');
const http = require('http');
const path = require('path');
const { getNodePath, getPythonPath, prependBundledPathDirs } = require('./runtime-paths');
const { createLogger } = require('./logger');
const { shouldAttachBackendAuth } = require('./security-utils');

/**
 * Flask backend lifecycle: spawn, readiness, shutdown, and project dev-server
 * cleanup. Extracted from main.js so the logic is testable without Electron or
 * real child processes; every external effect (process spawning, signalling,
 * external commands, HTTP requests, timers, the error dialog) is injected with
 * production-preserving defaults, following the runtime-paths.js /
 * security-utils.js / capture.js precedent.
 *
 * Ownership: this launch talks to and signals only the backend it spawned,
 * and the dev servers that backend reported starting. The backend prints a
 * per-launch readiness line on its stdout once its own socket is listening
 * (backend/local_server.py), and only that line marks it ready; nothing is
 * sent to the port before then, or after the child exits, so the API token
 * never reaches another program that happens to listen there. If the port is
 * taken the backend exits with BACKEND_PORT_IN_USE_EXIT_CODE and startup
 * reports it. Nothing kills whatever else listens on the port, at launch or
 * at quit, and no process is chosen by its name or command line.
 *
 * Project dev servers run in their own process groups, so stopping the
 * backend's group does not reach them. The backend reports each group it
 * starts and stops on the same stdout channel, prefixed with the readiness
 * line, and reports a group stopped as soon as it reaps the group's leader.
 * Which groups to stop is decided once, after the backend has exited and its
 * stdout has been read to the end ('close'), so the decision depends only on
 * the reports themselves, not on how the pipe chunked them or on when 'exit'
 * arrived. At quit the backend is therefore stopped first. If the output
 * does not end in time, the wait ends there, but that deadline proves
 * nothing about the reports still unread: on POSIX a group is signalled only
 * while its leader is still the very process the backend reported (the same
 * PID with the same start time, which the backend read from /bin/ps when it
 * started that leader and put in its report), at the deadline and after
 * 'close' alike, so a leader that was reaped, or whose ID now belongs to
 * another process, is never signalled, however late its report is read; nor
 * is a group reported without a start time. On Windows the
 * backend's forced tree kill also ends every tree it reported (each one was
 * started by the backend), so nothing is force-killed by a recorded ID after
 * that kill succeeds: those IDs are released with the backend.
 *
 * External commands run through execFileSync with argument arrays, never an
 * interpolated shell string (AGENTS.md: "Avoid interpolated shell commands.
 * Prefer argument arrays, execFile.").
 */

const FLASK_PORT = 5050;
const FLASK_API_TOKEN_HEADER = 'X-No-Code-Frontend-Builder-Token';
// Must match backend/local_server.py (READY_LINE_ENV, PORT_IN_USE_EXIT_CODE,
// GROUP_STARTED, GROUP_STOPPED).
const BACKEND_READY_LINE_ENV = 'NO_CODE_FRONTEND_BUILDER_READY_LINE';
const BACKEND_PORT_IN_USE_EXIT_CODE = 98;
const BACKEND_GROUP_STARTED = 'group-started';
const BACKEND_GROUP_STOPPED = 'group-stopped';
// A started report ends with the leader's start time, when the backend could read it.
const GROUP_REPORT = new RegExp(`^(${BACKEND_GROUP_STARTED}|${BACKEND_GROUP_STOPPED}) ([1-9][0-9]{0,9})(?: (.+))?$`);
// The backend gets this long to exit after SIGTERM before SIGKILL.
const BACKEND_KILL_GRACE_MS = 500;
// Its stdout normally ends together with it. If something else still holds
// the pipe, the wait for its last reports ends after this long, and only
// groups whose leaders are provably still running are stopped.
const BACKEND_OUTPUT_END_MS = 2000;
// Longest partial stdout line kept while waiting for its newline. The lines
// this module reads are short; a longer one is ordinary log output.
const MAX_PENDING_LINE = 4096;

// The start time /bin/ps reports for process `pid`, or null when there is no
// such process or ps cannot tell (POSIX). A PID passes to another process
// only after its holder is gone, so the same PID with the same start time
// (second resolution) is the same process. The backend reads it the same way
// (backend/local_server.py) for the reports it compares against.
function defaultProcessStartTime(pid) {
  try {
    const started = execFileSync('/bin/ps', ['-o', 'lstart=', '-p', String(pid)], {
      encoding: 'utf8',
      env: { ...process.env, LC_ALL: 'C' },
      stdio: ['ignore', 'pipe', 'ignore'],
      timeout: 2000,
    }).trim();
    return started || null;
  } catch {
    return null;
  }
}

// Under Electron this shows the real error dialog exactly as main.js did.
// Under plain Node (tests), require('electron') exports a binary path string,
// so `dialog` is undefined and this is a no-op.
function defaultShowErrorBox(title, content) {
  try {
    const { dialog } = require('electron');
    if (dialog && typeof dialog.showErrorBox === 'function') {
      dialog.showErrorBox(title, content);
    }
  } catch { /* not running under Electron */ }
}

/**
 * @param {object} options
 * @param {string} [options.platform] process.platform value ('win32', 'darwin', ...)
 * @param {number} [options.port] Flask port (fixed 5050 in production)
 * @param {string} [options.token] per-launch API token attached to backend requests
 * @param {string} [options.tokenHeader] header name carrying the token
 * @param {string} [options.readyLine] per-launch line the backend prints when it listens
 * @param {() => string} options.backendDir directory containing app.py
 * @param {() => string} options.baseDir NO_CODE_FRONTEND_BUILDER_BASE_DIR value
 * @param {() => string} options.projectsDir projects directory
 * @param {() => string} [options.appVersion] running app version for build metadata (app.getVersion())
 * @param {() => string} [options.resolveKiroBin] absolute kiro-cli path or '' (POSIX only;
 *   never called on Windows, where resolution would boot the WSL VM synchronously)
 * @param {Function} [options.spawnProcess] child_process.spawn
 * @param {Function} [options.execFile] child_process.execFileSync
 * @param {(pid: number, signal: string) => void} [options.killPid] process.kill
 * @param {(pid: number) => (string|null)} [options.processStartTime] start time of a process, or null (POSIX)
 * @param {Function} [options.httpRequest] http.request
 * @param {Function} [options.setTimeoutFn] setTimeout
 * @param {Function} [options.clearTimeoutFn] clearTimeout
 * @param {(p: string) => boolean} [options.exists] fs.existsSync
 * @param {object} [options.baseEnv] process.env
 * @param {() => string} [options.pythonPath] bundled Python resolver
 * @param {() => string} [options.nodePath] bundled Node resolver
 * @param {(title: string, content: string) => void} [options.showErrorBox] dialog.showErrorBox
 * @param {object} [options.logger] levelled logger (see logger.js); tests inject a capturing one
 */
function createBackendProcess(options = {}) {
  const {
    platform = process.platform,
    port = FLASK_PORT,
    token = crypto.randomBytes(32).toString('base64url'),
    tokenHeader = FLASK_API_TOKEN_HEADER,
    readyLine = `NCFB_BACKEND_READY ${crypto.randomBytes(16).toString('hex')}`,
    backendDir,
    baseDir,
    projectsDir,
    appVersion = () => '',
    resolveKiroBin = () => '',
    spawnProcess = spawn,
    execFile = execFileSync,
    killPid = (pid, signal) => process.kill(pid, signal),
    processStartTime = defaultProcessStartTime,
    httpRequest = http.request,
    setTimeoutFn = setTimeout,
    clearTimeoutFn = clearTimeout,
    exists = fs.existsSync,
    baseEnv = process.env,
    pythonPath = () => getPythonPath(),
    nodePath = () => getNodePath(),
    showErrorBox = defaultShowErrorBox,
    logger = createLogger('backend'),
  } = options;

  const isWindows = platform === 'win32';

  // The child this launch spawned. Kept after it exits or is stopped, so
  // shutdown and the SIGKILL escalation always act on that same child.
  let flaskProcess = null;
  let isQuitting = false;  // Track intentional shutdown to suppress false "crash" errors
  let shutdownPromise = null;
  let stopping = null;  // killFlaskProcess() result once the child was signalled

  // What this launch knows about the backend it spawned. Only a child that
  // printed this launch's readiness line, and has not exited or been told to
  // stop, is contacted; after that, whatever listens on the port belongs to
  // someone else.
  let backendReady = false;
  let backendExited = false;
  let backendExit = null;  // { code } or { error } once the child is gone
  let resolveExited = () => {};
  let exited = Promise.resolve();
  let flaskOutput = '';
  let readyWaiters = [];

  // Process groups (POSIX) or process trees (Windows) that the backend
  // reported starting for project dev servers and has not reported stopping,
  // each with the start time the backend reported for its leader (POSIX;
  // null when it reported none, and always on Windows). They are stopped once
  // (`groupsSettled`), when the backend's output has ended or stopped being
  // waited for; a report read after that is ignored.
  const ownedGroups = new Map();
  let groupsSettled = false;
  let outputSettled = false;  // the backend's output ended, or stopped being waited for
  let resolveOutputSettled = () => {};
  let outputSettledPromise = Promise.resolve();
  let outputTimer = null;
  let treeKilled = false;  // Windows: this launch's tree kill of the backend succeeded
  let pendingCrash = null;  // { code } of a crash, reported once its output has been read

  function settleWaiters(error) {
    const waiters = readyWaiters;
    readyWaiters = [];
    for (const settle of waiters) settle(error);
  }

  function markExited(exit) {
    if (backendExited) return;
    backendExited = true;
    backendExit = exit;
    resolveExited();
    if (!backendReady) settleWaiters(startupError());
  }

  // True only while this launch's own backend is listening: it announced
  // itself, has not exited, and has not been told to stop.
  function isServing() {
    return backendReady && !backendExited && stopping === null;
  }

  // A line from the child's stdout. Before readiness only the readiness line
  // counts; after it, only dev-server group reports carrying that same line
  // as a prefix. Only the child writes to this pipe, and it does not pass the
  // line on to its own children.
  function handleStdoutLine(line) {
    if (!backendReady) {
      if (line === readyLine) {
        backendReady = true;
        settleWaiters(null);
      }
      return;
    }
    if (!line.startsWith(`${readyLine} `)) return;
    const report = GROUP_REPORT.exec(line.slice(readyLine.length + 1));
    if (!report) return;
    if (groupsSettled) {
      logger.debug(`Ignoring a dev-server group report read after cleanup: ${report[1]} ${report[2]}`);
      return;
    }
    const pid = Number(report[2]);
    // Never init, this process, or the backend's own group (stopped
    // separately), and nothing outside the platform's PID range.
    if (pid <= 1 || pid > 0x7fffffff || pid === flaskProcess?.pid || pid === process.pid) return;
    if (report[1] === BACKEND_GROUP_STOPPED) {
      ownedGroups.delete(pid);
      return;
    }
    // The backend read the leader's start time when it started it, before
    // anything could reap it. Nothing is read here: by the time this line is
    // read, the PID may already belong to another process.
    ownedGroups.set(pid, isWindows ? null : (report[3] ?? null));
  }

  // POSIX: whether `pid` is still the leader the backend reported, the same
  // process it started. Once that leader has exited and been reaped (by the
  // backend, or by the system after the backend exited), its ID, and so its
  // group ID, may belong to another process.
  function stillReportedLeader(pid, started) {
    return started !== null && processStartTime(pid) === started;
  }

  // Stop the dev-server groups the backend reported and has not reported
  // stopping. Each is signalled once, SIGKILL to the whole group on POSIX (as
  // the earlier command-line sweep sent) and a forced tree kill on Windows.
  // Runs only from settleOutput(): until the backend's output has been read,
  // a group it has already reaped may still be listed here. `complete` says
  // whether it has been read to the end; when it has not (the deadline), a
  // stop report may still be unread, so on POSIX only a leader proven to be
  // the one reported is signalled (as after 'close'), and on Windows, with
  // no such proof, no recorded tree is force-killed.
  function stopOwnedGroups(complete) {
    groupsSettled = true;
    if (ownedGroups.size === 0) return;
    const groups = [...ownedGroups];
    ownedGroups.clear();
    if (treeKilled) {
      // Each was started by the backend, so its tree ended with the
      // backend's; its ID may already belong to another process.
      logger.debug(`${groups.length} project dev-server tree(s) ended with the backend's process tree`);
      return;
    }
    if (isWindows && !complete) {
      logger.warn(`Not force-killing ${groups.length} project dev-server tree(s): the backend's output did not end, ` +
        'so a report that one has stopped may be unread');
      return;
    }
    logger.debug(`Stopping ${groups.length} project dev-server group(s) started by this backend`);
    for (const [pid, started] of groups) {
      if (!isWindows && !stillReportedLeader(pid, started)) {
        logger.warn(started === null
          ? `Not signalling dev-server group ${pid}: the backend reported no start time for its leader, so ` +
            'its ID cannot be shown to be that leader\'s; anything in that group may still be running'
          : `Not signalling dev-server group ${pid}: its leader has exited, or its ID now belongs to ` +
            'another process; anything it left running in that group may still be running');
        continue;
      }
      try {
        if (isWindows) {
          execFile('taskkill', ['/F', '/T', '/PID', String(pid)], { stdio: 'ignore', timeout: 10000, windowsHide: true });
        } else {
          killPid(-pid, 'SIGKILL');
        }
      } catch {
        // Already gone.
      }
    }
  }

  // The backend's output has ended ('close', `complete`), so every report it
  // wrote has been read: stop the groups still open, then report a crash.
  // Also runs, not `complete`, when the output does not end in time after
  // the exit (BACKEND_OUTPUT_END_MS).
  function settleOutput(complete) {
    if (outputSettled) return;
    outputSettled = true;
    if (outputTimer !== null) {
      clearTimeoutFn(outputTimer);
      outputTimer = null;
    }
    stopOwnedGroups(complete);
    resolveOutputSettled();
    if (pendingCrash) {
      const { code } = pendingCrash;
      pendingCrash = null;
      showErrorBox('Backend Crashed', `Flask exited with code ${code}\n\nOutput:\n${flaskOutput.slice(-2000)}`);
    }
  }

  // Bound the wait for the output to end, from now.
  function limitOutputWait() {
    if (outputSettled || outputTimer !== null) return;
    outputTimer = setTimeoutFn(() => {
      outputTimer = null;
      if (outputSettled) return;
      logger.warn('Backend output did not end after it exited; stopping the dev servers still provably running');
      settleOutput(false);
    }, BACKEND_OUTPUT_END_MS);
    outputTimer?.unref?.();
  }

  function startupError() {
    if (backendExit?.error) {
      return new Error(`Failed to start backend:\n\n${backendExit.error.message}\n\nPython path: ${pythonPath()}`);
    }
    if (backendExit && backendExit.code === BACKEND_PORT_IN_USE_EXIT_CODE) {
      const error = new Error(
        `Port ${port} is already in use by another program, so No-Code Frontend Builder ` +
        `cannot start its local service.\n\n` +
        `Quit the program that is using port ${port}, or restart your computer, ` +
        `then open No-Code Frontend Builder again.`);
      error.title = `Port ${port} Is in Use`;
      return error;
    }
    if (backendExit && backendReady) {
      return new Error(`The backend stopped (code ${backendExit.code}).`);
    }
    if (backendExit) {
      return new Error(
        `The backend exited before it was ready (code ${backendExit.code}).\n\n` +
        `Output:\n${flaskOutput.slice(-2000)}`);
    }
    return new Error('The backend was not started.');
  }

  // Start Flask backend
  function startFlask() {
    const python = pythonPath();
    const backendPath = backendDir();
    const basePath = baseDir();
    const appVersionValue = appVersion();

    // Set up environment with bundled Node.js path. The platform's own path
    // rules apply (path.win32 on Windows, path.posix elsewhere), as with the
    // host `path` module in production. Without a bundled Node, nodePath() is
    // the bare 'node' (dirname '.'), which is not put on PATH: the inherited
    // PATH is passed through as it is.
    const nodeBinPath = (isWindows ? path.win32 : path.posix).dirname(nodePath());

    // Resolve kiro-cli once and propagate the absolute path to the Python backend.
    // Env vars propagate parent->child, which sidesteps the GUI-PATH problem
    // (Electron doesn't inherit the user's shell PATH).
    //
    // Windows: skip resolution here — it would boot the WSL VM synchronously
    // (15-30s cold start) and delay launch. The backend invokes kiro-cli through
    // a WSL login shell, which resolves the bare 'kiro-cli' token from the
    // user's own PATH (see platform_utils.get_kiro_bin fallback).
    let kiroBin = '';
    if (!isWindows) {
      kiroBin = resolveKiroBin() || '';
    }
    if (kiroBin) {
      logger.info('Resolved kiro-cli for backend:', kiroBin);
    } else {
      logger.info('kiro-cli resolution deferred to backend (WSL login shell / PATH lookup)');
    }

    const env = {
      ...baseEnv,
      FLASK_ENV: 'production',
      NO_CODE_FRONTEND_BUILDER_BASE_DIR: basePath,
      NO_CODE_FRONTEND_BUILDER_PROJECTS_DIR: projectsDir(),
      NO_CODE_FRONTEND_BUILDER_USE_WSL: isWindows ? '1' : '0',
      NO_CODE_FRONTEND_BUILDER_KIRO_BIN: kiroBin,
      NO_CODE_FRONTEND_BUILDER_API_TOKEN: token,
      // Printed by the backend on stdout once it is listening; see waitForFlask.
      [BACKEND_READY_LINE_ENV]: readyLine,
      // The running app version, surfaced in each project's build metadata.
      // Sourced from main.js (app.getVersion()); empty under plain-Node tests,
      // where the backend falls back to desktop/package.json or its constant.
      NCFB_APP_VERSION: appVersionValue,
      // UTF-8 mode: open()/read_text() without an encoding then mean UTF-8
      // instead of the Windows ANSI code page (cp1252).
      PYTHONUTF8: '1',
      // No __pycache__ next to the sources. In the packaged app those sit
      // inside the bundle, and the first launch wrote 31 cache directories
      // there, which breaks a signed bundle's code signature. Costs about
      // 0.6 s of backend startup per launch (measured on 3.0.0 test builds).
      PYTHONDONTWRITEBYTECODE: '1',
      PATH: prependBundledPathDirs([nodeBinPath], baseEnv.PATH, { platform }),
    };

    // Resolved configuration stays at info: it is the first thing to check
    // when a packaged app fails to start. The token in `env` is never logged.
    logger.info('=== Starting Flask ===');
    logger.info('Python:', python);
    logger.info('Backend:', backendPath);
    logger.info('Base dir:', basePath);
    logger.info('Projects:', env.NO_CODE_FRONTEND_BUILDER_PROJECTS_DIR);
    logger.info('Node bin:', nodeBinPath);

    exited = new Promise((resolve) => { resolveExited = resolve; });
    outputSettledPromise = new Promise((resolve) => { resolveOutputSettled = resolve; });
    flaskProcess = spawnProcess(python, ['app.py'], {
      cwd: backendPath,
      env: env,
      stdio: ['ignore', 'pipe', 'pipe'],
      detached: !isWindows  // Create process group on Unix for clean shutdown
    });

    let stdoutLine = '';

    flaskProcess.stdout.on('data', (data) => {
      const msg = data.toString();
      flaskOutput += msg;
      logger.info(`Flask stdout: ${msg}`);
      const lines = (stdoutLine + msg).split(/\r?\n/);
      stdoutLine = lines.pop();
      if (stdoutLine.length > MAX_PENDING_LINE) stdoutLine = '';
      for (const line of lines) handleStdoutLine(line.trim());
    });

    flaskProcess.stderr.on('data', (data) => {
      const msg = data.toString();
      flaskOutput += msg;
      // Werkzeug writes its request log to stderr too, so backend stderr is
      // not necessarily an error; warn keeps it on the stderr channel without
      // tagging every request line as a failure.
      logger.warn(`Flask stderr: ${msg}`);
    });

    flaskProcess.on('error', (err) => {
      logger.error('Failed to start Flask:', err);
      // A pending waitForFlask reports the failure as the startup error.
      const reported = readyWaiters.length > 0;
      markExited({ error: err });
      if (!reported) {
        showErrorBox('Backend Error', `Failed to start backend:\n\n${err.message}\n\nPython path: ${python}`);
      }
    });

    flaskProcess.on('exit', (code) => {
      const crashed = code !== 0 && code !== null && !isQuitting;
      (crashed ? logger.error : logger.info)(`Flask exited with code ${code}`);
      const reported = !backendReady && readyWaiters.length > 0;
      markExited({ code });
      // Its dev servers outlive it in their own groups; nothing else would
      // stop them. Its last reports may still be in the pipe, so they are
      // stopped on 'close', and the crash is reported after that.
      if (crashed && !reported) pendingCrash = { code };
      limitOutputWait();
    });

    // Emitted after 'exit' (or a spawn 'error'), once the child's stdout and
    // stderr have ended.
    flaskProcess.on('close', (code) => {
      markExited({ code });
      settleOutput(true);
    });

    return flaskOutput;
  }

  // Wait until the spawned backend prints this launch's readiness line. No
  // request is made to the port: until that line arrives, nothing shows that
  // the listener there is this launch's backend rather than another program.
  function waitForFlask(timeout = 30000) {
    return new Promise((resolve, reject) => {
      if (!flaskProcess || backendExited) {
        reject(startupError());
        return;
      }
      if (backendReady) {
        resolve();
        return;
      }
      let timer = null;
      const settle = (error) => {
        if (timer !== null) clearTimeoutFn(timer);
        readyWaiters = readyWaiters.filter((waiter) => waiter !== settle);
        if (error) reject(error);
        else resolve();
      };
      readyWaiters.push(settle);
      timer = setTimeoutFn(() => {
        const python = pythonPath();
        settle(new Error(
          `Flask failed to start within ${timeout/1000} seconds.\n\n` +
          `Diagnostics:\n` +
          `• Python path: ${python}\n` +
          `• Python exists: ${exists(python)}\n` +
          `• Last output: ${flaskOutput.trim().split('\n').pop() || 'None'}\n\n` +
          `Common causes:\n` +
          `• Python binary incompatible with this Mac\n\n` +
          `Check Console.app for detailed logs.`
        ));
      }, timeout);
    });
  }

  // Send `signal` to the backend's process group, or to the child itself if
  // the group is gone.
  function signalBackend(child, signal) {
    try {
      killPid(-child.pid, signal);
    } catch {
      try {
        child.kill(signal);
      } catch {
        // Already dead
      }
    }
  }

  // Stop the backend this launch spawned (its process group on POSIX, its
  // process tree on Windows). A child that already exited is not signalled:
  // its PID, and on POSIX its group ID, may belong to another process by now.
  // On POSIX the same child gets SIGKILL if it is still running after the
  // grace period. Resolves once the child has exited, or after that SIGKILL.
  function killFlaskProcess() {
    isQuitting = true;  // Mark intentional shutdown to suppress false "crash" errors

    const child = flaskProcess;
    if (stopping) return stopping;
    if (!child || backendExited) return Promise.resolve();

    logger.info('Killing Flask process...');
    if (isWindows) {
      try {
        // Windows: use taskkill to force kill the process tree
        execFile('taskkill', ['/F', '/T', '/PID', String(child.pid)], { stdio: 'ignore' });
        treeKilled = true;
      } catch (err) {
        logger.warn('Error killing Flask process:', err.message);
        // Fallback to simple kill
        try {
          child.kill('SIGKILL');
        } catch (e) {
          // Already dead
        }
      }
      stopping = Promise.resolve();
      return stopping;
    }

    // macOS/Linux: the process group holds Flask and its own children.
    signalBackend(child, 'SIGTERM');
    stopping = new Promise((resolve) => {
      const timer = setTimeoutFn(() => {
        if (!backendExited) {
          logger.warn('Flask did not exit after SIGTERM; sending SIGKILL');
          signalBackend(child, 'SIGKILL');
        }
        resolve();
      }, BACKEND_KILL_GRACE_MS);
      exited.then(() => {
        clearTimeoutFn(timer);
        resolve();
      });
    });
    return stopping;
  }

  function requestProjectCleanup() {
    return new Promise((resolve) => {
      let settled = false;
      let request;
      const finish = (success) => {
        if (settled) return;
        settled = true;
        clearTimeoutFn(timer);
        if (!success) request?.destroy();
        resolve(success);
      };
      // An absolute deadline also covers a response that sends data forever.
      const timer = setTimeoutFn(() => finish(false), 15000);
      try {
        request = httpRequest({
          hostname: '127.0.0.1',
          port,
          path: '/api/projects/stop-all',
          method: 'POST',
          headers: { [tokenHeader]: token, 'Content-Length': '0' },
        }, (response) => {
          response.on('end', () => finish(response.statusCode === 200));
          response.on('error', () => finish(false));
          response.on('aborted', () => finish(false));
          response.resume();
        });
        request.on('error', () => finish(false));
        request.end();
      } catch {
        finish(false);
      }
    });
  }

  function shutdown() {
    if (shutdownPromise) return shutdownPromise;
    isQuitting = true;
    shutdownPromise = (async () => {
      if (!flaskProcess) return;
      // Only a backend that announced itself, and is still running, is asked
      // to clean up; the token is never sent to the port otherwise.
      try {
        if (isServing() && !await requestProjectCleanup()) {
          logger.warn('Backend cleanup did not complete; stopping the dev servers it reported');
        }
      } finally {
        // Whatever the backend did not report stopping (a cleanup that failed,
        // or a build still running) is stopped after the backend: the cleanup
        // response can be read before the reports the backend wrote ahead of
        // it, and only the end of its output shows that none is still unread.
        await killFlaskProcess();
        if (treeKilled) {
          settleOutput(false);  // nothing is left to stop by a recorded ID (see stopOwnedGroups)
        } else {
          limitOutputWait();
          await outputSettledPromise;
        }
      }
    })();
    return shutdownPromise;
  }

  // The onBeforeSendHeaders response for a renderer request to the backend's
  // address (main.js). Once this launch's backend has exited or been told to
  // stop, the request is cancelled, so neither the token nor the request
  // reaches a program that took the port since. While it serves, only the
  // main frame's requests to exactly that address carry the token.
  function authorizeRendererRequest(details, mainFrame) {
    if (!isServing()) return { cancel: true };
    const requestHeaders = { ...details.requestHeaders };
    if (shouldAttachBackendAuth(details, mainFrame, port)) {
      requestHeaders[tokenHeader] = token;
    }
    return { requestHeaders };
  }

  return {
    port,
    token,
    tokenHeader,
    authorizeRendererRequest,
    isServing,
    killFlaskProcess,
    startFlask,
    shutdown,
    waitForFlask,
  };
}

function createQuitHandler(shutdown, quit) {
  let pending = false;
  let finished = false;
  return (event) => {
    if (finished) return;
    event.preventDefault();
    if (pending) return;
    pending = true;
    Promise.resolve().then(shutdown).finally(() => {
      finished = true;
      quit();
    }).catch(() => {});
  };
}

module.exports = {
  BACKEND_GROUP_STARTED,
  BACKEND_GROUP_STOPPED,
  BACKEND_PORT_IN_USE_EXIT_CODE,
  BACKEND_READY_LINE_ENV,
  FLASK_API_TOKEN_HEADER,
  FLASK_PORT,
  createBackendProcess,
  createQuitHandler,
};
