// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Find kiro-cli the way the user's Terminal does (macOS and Linux).
 *
 * An app launched from Finder or the Dock does not read the user's shell
 * profile, so its PATH is minimal. The fixed install-folder probes in
 * main.js then either miss a kiro-cli installed somewhere else (mise, asdf,
 * a custom prefix) or pick an older copy that sits earlier in the probe list,
 * and `kiro-cli whoami` fails against that copy while the same command works
 * in Terminal. Asking the login shell gives the copy the Terminal would run.
 *
 * The shell runs a constant script: nothing from the environment, settings or
 * project data is put into it. Profile output (motd, plugin banners) is
 * ignored by reading only the text between two markers, and the answer is
 * accepted only if it is an absolute path to an executable file. Each attempt
 * gives up after LOOKUP_TIMEOUT_MS, so a slow or interactive profile cannot
 * hold up startup for long; the caller then falls back to its probes.
 */

const { spawnSync } = require('child_process');
const fs = require('fs');
const os = require('os');
const path = require('path');

const MARK = '__NCFB_KIRO_CLI__';
const LOOKUP_SCRIPT = `printf '${MARK}%s${MARK}' "$(command -v kiro-cli)"`;
const LOOKUP_TIMEOUT_MS = 5000;
// Login only first (fast), then login + interactive (reads .zshrc/.bashrc).
const SHELL_FLAGS = ['-lc', '-ilc'];

function isExecutableFile(p) {
  try {
    fs.accessSync(p, fs.constants.X_OK);
    return fs.statSync(p).isFile();
  } catch {
    return false;
  }
}

/** The user's login shell: $SHELL, else the account's shell, else zsh. */
function loginShell(env = process.env) {
  const candidates = [env.SHELL];
  try {
    candidates.push(os.userInfo().shell);
  } catch {
    // No passwd entry (rare); fall through to the default.
  }
  candidates.push('/bin/zsh');
  return candidates.find(s => typeof s === 'string' && path.isAbsolute(s) && isExecutableFile(s)) || null;
}

/** The path between the last pair of markers, or null. */
function parseLookupOutput(stdout) {
  const text = typeof stdout === 'string' ? stdout : '';
  const end = text.lastIndexOf(MARK);
  if (end < 0) return null;
  const start = text.lastIndexOf(MARK, end - 1);
  if (start < 0) return null;
  const value = text.slice(start + MARK.length, end).trim();
  return value || null;
}

/**
 * Absolute path of the kiro-cli the user's login shell resolves, or null.
 *
 * Tries a login shell first (`-lc`: .zprofile, .bash_profile, .profile),
 * which starts in well under a second. Only when that finds nothing does it
 * try a login + interactive shell (`-ilc`), which also reads .zshrc/.bashrc
 * but can take seconds with plugin-heavy profiles; the window waits for this
 * lookup, so the slow path is reserved for installs the fast one cannot see.
 * A timed-out first attempt skips the second, bounding the wait.
 *
 * @param {object} [options]
 * @param {string|null} [options.shell] shell to ask (default: loginShell())
 * @param {typeof spawnSync} [options.run] process runner (tests)
 * @param {number} [options.timeoutMs] per attempt
 * @param {NodeJS.ProcessEnv} [options.env]
 * @returns {{ path: string, shell: string, flags: string } | null}
 */
function findKiroCliViaLoginShell({ shell, run = spawnSync, timeoutMs = LOOKUP_TIMEOUT_MS, env = process.env } = {}) {
  const sh = shell === undefined ? loginShell(env) : shell;
  if (!sh) return null;
  for (const flags of SHELL_FLAGS) {
    let result;
    try {
      result = run(sh, [flags, LOOKUP_SCRIPT], {
        encoding: 'utf8',
        timeout: timeoutMs,
        stdio: ['ignore', 'pipe', 'ignore'],
        env,
      });
    } catch {
      return null;
    }
    if (!result || result.error) return null;
    const found = parseLookupOutput(result.stdout);
    if (found && path.isAbsolute(found) && isExecutableFile(found)) return { path: found, shell: sh, flags };
  }
  return null;
}

module.exports = {
  LOOKUP_SCRIPT,
  LOOKUP_TIMEOUT_MS,
  SHELL_FLAGS,
  findKiroCliViaLoginShell,
  loginShell,
  parseLookupOutput,
};
