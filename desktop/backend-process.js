// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

const { spawn, execFileSync } = require('child_process');
const crypto = require('crypto');
const fs = require('fs');
const http = require('http');
const path = require('path');
const { getNodePath, getPythonPath } = require('./runtime-paths');
const { createLogger } = require('./logger');
const { powershellEncodedCommandArgs } = require('./security-utils');

// Stops project dev servers (node.exe whose command line contains
// $env:NCFB_PROJECTS_DIR). Windows paths are case-insensitive, hence
// OrdinalIgnoreCase rather than -like.
const KILL_DEV_SERVERS_PS = [
  '$dir = $env:NCFB_PROJECTS_DIR',
  'if ($dir) {',
  "  Get-CimInstance Win32_Process -Filter \"Name = 'node.exe'\" |",
  '    Where-Object { $_.CommandLine -and $_.CommandLine.IndexOf($dir, [System.StringComparison]::OrdinalIgnoreCase) -ge 0 } |',
  '    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }',
  '}',
].join('\n');

/**
 * Flask backend lifecycle: orphan cleanup, spawn, health probe, shutdown, and
 * project dev-server cleanup. Extracted from main.js so the logic is testable
 * without Electron or real child processes; every external effect (process
 * spawning, signalling, external commands, HTTP probing, timers, the error
 * dialog) is injected with production-preserving defaults, following the
 * runtime-paths.js / security-utils.js / capture.js precedent.
 *
 * External commands run through execFileSync with argument arrays, never an
 * interpolated shell string (AGENTS.md: "Avoid interpolated shell commands.
 * Prefer argument arrays, execFile."). Where the code already knows a PID it
 * signals the process directly instead of matching command lines.
 */

const FLASK_PORT = 5050;
const FLASK_API_TOKEN_HEADER = 'X-No-Code-Frontend-Builder-Token';

// Escape ERE metacharacters so a projects directory containing characters
// like "(" or "[" matches literally in pkill -f patterns. Escaping only the
// metacharacters keeps the pattern byte-identical for ordinary paths.
function escapeRegExp(value) {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

// Synchronous JS delay replacing the old `execSync('sleep 0.5')`: the orphan
// cleanup runs synchronously during startup/shutdown, so the grace period
// between SIGTERM and SIGKILL must block without spawning a shell.
function sleepSyncDefault(ms) {
  Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);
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
 * @param {() => string} options.backendDir directory containing app.py
 * @param {() => string} options.baseDir NO_CODE_FRONTEND_BUILDER_BASE_DIR value
 * @param {() => string} options.projectsDir projects directory
 * @param {() => string} [options.appVersion] running app version for build metadata (app.getVersion())
 * @param {() => string} [options.resolveKiroBin] absolute kiro-cli path or '' (POSIX only;
 *   never called on Windows, where resolution would boot the WSL VM synchronously)
 * @param {Function} [options.spawnProcess] child_process.spawn
 * @param {Function} [options.execFile] child_process.execFileSync
 * @param {(pid: number, signal: string) => void} [options.killPid] process.kill
 * @param {(ms: number) => void} [options.sleepSync] synchronous delay
 * @param {Function} [options.httpGet] http.get
 * @param {Function} [options.httpRequest] http.request
 * @param {Function} [options.setTimeoutFn] setTimeout
 * @param {Function} [options.clearTimeoutFn] clearTimeout
 * @param {() => number} [options.now] Date.now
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
    backendDir,
    baseDir,
    projectsDir,
    appVersion = () => '',
    resolveKiroBin = () => '',
    spawnProcess = spawn,
    execFile = execFileSync,
    killPid = (pid, signal) => process.kill(pid, signal),
    sleepSync = sleepSyncDefault,
    httpGet = http.get,
    httpRequest = http.request,
    setTimeoutFn = setTimeout,
    clearTimeoutFn = clearTimeout,
    now = Date.now,
    exists = fs.existsSync,
    baseEnv = process.env,
    pythonPath = () => getPythonPath(),
    nodePath = () => getNodePath(),
    showErrorBox = defaultShowErrorBox,
    logger = createLogger('backend'),
  } = options;

  const isWindows = platform === 'win32';

  let flaskProcess = null;
  let isQuitting = false;  // Track intentional shutdown to suppress false "crash" errors
  let shutdownPromise = null;

  // Kill any orphaned processes on the Flask port
  function killOrphanedProcesses() {
    logger.debug(`Checking for orphaned processes on port ${port}...`);

    try {
      if (isWindows) {
        // Windows: use netstat to find PID, then taskkill. The old
        // `netstat -ano | findstr :<port>` shell pipeline is replaced by
        // running netstat directly and filtering the same substring in JS.
        try {
          const result = execFile('netstat', ['-ano'], { encoding: 'utf8', stdio: ['pipe', 'pipe', 'pipe'] });
          const pids = listeningPidsOnPort(result, port);

          for (const pid of pids) {
            logger.info(`Killing orphaned process PID ${pid} on port ${port}`);
            try {
              execFile('taskkill', ['/F', '/PID', pid], { stdio: 'ignore' });
            } catch (e) {
              // Process may have already exited
            }
          }
        } catch (e) {
          // No process found on port - this is fine
        }
      } else {
        // macOS/Linux: use lsof to find processes, then signal them directly
        // (the PIDs are known, so no `kill` subprocess is needed).
        try {
          // Electron is a client of this port during shutdown, not the server.
          const result = execFile('lsof', ['-nP', '-t', '-a', `-iTCP:${port}`, '-sTCP:LISTEN'], {
            encoding: 'utf8', stdio: ['pipe', 'pipe', 'pipe'],
          });
          const pids = result.trim().split('\n').filter(p => /^\d+$/.test(p) && Number(p) > 1 && Number(p) !== process.pid);

          for (const pid of pids) {
            logger.info(`Killing orphaned process PID ${pid} on port ${port}`);
            try {
              // Try SIGTERM first, then SIGKILL
              killPid(Number(pid), 'SIGTERM');
              // Give it a moment to die gracefully
              sleepSync(500);
              // Force kill if still running
              try {
                killPid(Number(pid), 'SIGKILL');
              } catch (e) {
                // Already dead - good
              }
            } catch (e) {
              // Process may have already exited
            }
          }
        } catch (e) {
          // No process found on port - this is fine
        }
      }
    } catch (err) {
      logger.warn('Error checking for orphaned processes:', err.message);
    }
  }

  // Start Flask backend
  function startFlask() {
    const python = pythonPath();
    const backendPath = backendDir();
    const basePath = baseDir();
    const appVersionValue = appVersion();

    // Set up environment with bundled Node.js path
    const nodeBinPath = path.dirname(nodePath());
    const pathSep = isWindows ? ';' : ':';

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
      PATH: `${nodeBinPath}${pathSep}${baseEnv.PATH}`
    };

    // Resolved configuration stays at info: it is the first thing to check
    // when a packaged app fails to start. The token in `env` is never logged.
    logger.info('=== Starting Flask ===');
    logger.info('Python:', python);
    logger.info('Backend:', backendPath);
    logger.info('Base dir:', basePath);
    logger.info('Projects:', env.NO_CODE_FRONTEND_BUILDER_PROJECTS_DIR);
    logger.info('Node bin:', nodeBinPath);

    flaskProcess = spawnProcess(python, ['app.py'], {
      cwd: backendPath,
      env: env,
      stdio: ['ignore', 'pipe', 'pipe'],
      detached: !isWindows  // Create process group on Unix for clean shutdown
    });

    let flaskOutput = '';

    flaskProcess.stdout.on('data', (data) => {
      const msg = data.toString();
      flaskOutput += msg;
      logger.info(`Flask stdout: ${msg}`);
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
      showErrorBox('Backend Error', `Failed to start backend:\n\n${err.message}\n\nPython path: ${python}`);
    });

    flaskProcess.on('exit', (code) => {
      const crashed = code !== 0 && code !== null && !isQuitting;
      (crashed ? logger.error : logger.info)(`Flask exited with code ${code}`);
      if (crashed) {
        showErrorBox('Backend Crashed', `Flask exited with code ${code}\n\nOutput:\n${flaskOutput.slice(-2000)}`);
      }
    });

    return flaskOutput;
  }

  // Wait for Flask to be ready
  function waitForFlask(timeout = 30000) {
    return new Promise((resolve, reject) => {
      const startTime = now();
      let lastError = '';

      const check = () => {
        if (now() - startTime > timeout) {
          const python = pythonPath();
          const pythonExists = exists(python);

          reject(new Error(
            `Flask failed to start within ${timeout/1000} seconds.\n\n` +
            `Diagnostics:\n` +
            `• Python path: ${python}\n` +
            `• Python exists: ${pythonExists}\n` +
            `• Last error: ${lastError || 'None'}\n\n` +
            `Common causes:\n` +
            `• Port ${port} already in use\n` +
            `• Python binary incompatible with this Mac\n\n` +
            `Check Console.app for detailed logs.`
          ));
          return;
        }

        const request = httpGet({
          hostname: '127.0.0.1',
          port: port,
          path: '/api/health',
          headers: { [tokenHeader]: token },
        }, (res) => {
          if (res.statusCode === 200) {
            resolve();
          } else {
            lastError = `HTTP ${res.statusCode}`;
            setTimeoutFn(check, 200);
          }
        });
        request.on('error', (err) => {
          lastError = err.message;
          setTimeoutFn(check, 200);
        });
      };
      check();
    });
  }

  // Kill all Vite/Node dev servers spawned for projects. Their PIDs are not
  // tracked here (the Flask backend spawns them), so command-line matching
  // remains — but through argument arrays, never an interpolated shell string.
  function killAllProjectDevServers() {
    const dir = projectsDir();

    logger.debug('Killing all project dev servers...');

    try {
      if (isWindows) {
        // Windows: stop node.exe processes whose command line contains the
        // projects directory. Through PowerShell CIM, not wmic: wmic is no
        // longer installed on Windows 11 24H2 / Server 2025, where it failed
        // silently. The directory is passed in the environment rather than
        // the script, so a quote or $ in the path cannot alter the command.
        try {
          execFile('powershell.exe', powershellEncodedCommandArgs(KILL_DEV_SERVERS_PS), {
            stdio: 'ignore',
            timeout: 15000,
            windowsHide: true,
            env: { ...baseEnv, NCFB_PROJECTS_DIR: dir },
          });
        } catch (e) {
          // PowerShell unavailable or timed out; the backend's taskkill /T
          // already took down the dev servers it started.
        }
      } else {
        // macOS/Linux: use pkill to kill node processes running vite from the
        // projects directory. pkill -f matches an ERE, so the directory must
        // be escaped or a path containing "(" silently never matches.
        const escapedDir = escapeRegExp(dir);
        try {
          // Kill any node process whose command line contains our projects directory and vite
          execFile('pkill', ['-9', '-f', `node.*${escapedDir}.*vite`], { stdio: 'ignore' });
        } catch (e) {
          // pkill returns non-zero if no processes matched, which is fine
        }

        // Also kill any npm processes from our projects directory
        try {
          execFile('pkill', ['-9', '-f', `npm.*${escapedDir}`], { stdio: 'ignore' });
        } catch (e) {
          // May fail if no matching processes
        }
      }

      logger.debug('Project dev servers cleanup complete');
    } catch (err) {
      logger.warn('Error killing project dev servers:', err.message);
    }
  }

  // Robust Flask process cleanup
  function killFlaskProcess() {
    isQuitting = true;  // Mark intentional shutdown to suppress false "crash" errors

    if (flaskProcess) {
      logger.info('Killing Flask process...');
      try {
        if (isWindows) {
          // Windows: use taskkill to force kill the process tree
          execFile('taskkill', ['/F', '/T', '/PID', String(flaskProcess.pid)], { stdio: 'ignore' });
        } else {
          // macOS/Linux: kill the process group to get Flask + any children
          try {
            killPid(-flaskProcess.pid, 'SIGTERM');
          } catch (e) {
            // Process group kill failed, try direct kill
            flaskProcess.kill('SIGTERM');
          }

          // Give it a moment, then force kill. NOTE: flaskProcess is nulled
          // synchronously below, before this timer fires, so in practice the
          // callback throws on the null reference and both kills are
          // swallowed by their catch blocks. Preserved exactly as main.js
          // behaved (the process group already got SIGTERM above).
          setTimeoutFn(() => {
            try {
              killPid(-flaskProcess.pid, 'SIGKILL');
            } catch (e) {
              try {
                flaskProcess.kill('SIGKILL');
              } catch (e2) {
                // Already dead
              }
            }
          }, 500);
        }
      } catch (err) {
        logger.warn('Error killing Flask process:', err.message);
        // Fallback to simple kill
        try {
          flaskProcess.kill('SIGKILL');
        } catch (e) {
          // Already dead
        }
      }
      flaskProcess = null;
    }

    // Also clean up any orphans on the port as a safety net
    killOrphanedProcesses();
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
      try {
        if (!await requestProjectCleanup()) {
          logger.warn('Backend cleanup did not complete; using process cleanup fallback');
        }
      } finally {
        killAllProjectDevServers();
        killFlaskProcess();
      }
    })();
    return shutdownPromise;
  }

  return {
    port,
    token,
    tokenHeader,
    killAllProjectDevServers,
    killFlaskProcess,
    killOrphanedProcesses,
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

/**
 * PIDs of TCP sockets LISTENING on exactly `port`, parsed from `netstat -ano`.
 *
 * The sweep force-kills these, so the match must be exact: the old
 * `line.includes(':5050')` also matched ports 50500-50509 (inside Windows'
 * dynamic range), and any row whose *foreign* address used such a port, and
 * killed whichever unrelated process owned it.
 * Row shape: `  TCP    127.0.0.1:5050    0.0.0.0:0    LISTENING    1234`
 * (IPv6 local addresses look like `[::1]:5050`).
 */
function listeningPidsOnPort(netstatOutput, port) {
  const pids = new Set();
  const wanted = String(port);
  for (const line of String(netstatOutput).split(/\r?\n/)) {
    const parts = line.trim().split(/\s+/);
    if (parts.length < 5 || parts[0].toUpperCase() !== 'TCP') continue;
    if (parts[3].toUpperCase() !== 'LISTENING') continue;
    const local = parts[1];
    const localPort = local.slice(local.lastIndexOf(':') + 1);
    const pid = parts[4];
    if (localPort === wanted && /^[1-9][0-9]*$/.test(pid)) pids.add(pid);
  }
  return pids;
}

module.exports = {
  FLASK_API_TOKEN_HEADER,
  FLASK_PORT,
  createBackendProcess,
  createQuitHandler,
  listeningPidsOnPort,
};
