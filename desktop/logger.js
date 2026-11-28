// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

const util = require('util');

/**
 * Structured logging for the Electron main process.
 *
 * Every line has the shape
 *
 *   <ISO timestamp> [LEVEL] <component>: <message>
 *
 * so the output of a packaged app launched from a terminal can be read (and
 * grepped) by level and by the module that produced it. Messages are
 * formatted with util.format, exactly as console.log formats its arguments,
 * so a non-string argument (an Error, an object) renders as it always did and
 * never throws.
 *
 * Streams: debug and info go to the console's stdout channel, warn and error
 * to its stderr channel — the same split the bare console.* calls used, so a
 * user reading either stream sees the same information, now tagged. The
 * default sinks are console.log / console.error rather than raw stream
 * writes so the console's handling of closed or broken output (a packaged app
 * launched from Finder) is preserved. Nothing is written to disk: a log file
 * would be a new storage surface outside the threat model.
 *
 * debug output is opt-in: pass `--verbose` on the command line
 * (`npm start -- --verbose`, or `<App> --verbose` for a packaged build) or set
 * NO_CODE_FRONTEND_BUILDER_VERBOSE to any value other than "", "0" or
 * "false". The environment variable follows the NO_CODE_FRONTEND_BUILDER_*
 * naming the app already uses for its other settings.
 *
 * Sinks, verbosity and the clock are injectable, following the pattern of
 * runtime-paths.js and backend-process.js, so tests can capture output
 * deterministically while production uses the defaults.
 */

const VERBOSE_FLAG = '--verbose';
const VERBOSE_ENV = 'NO_CODE_FRONTEND_BUILDER_VERBOSE';

const LEVELS = Object.freeze({
  debug: 10,
  info: 20,
  warn: 30,
  error: 40,
});

const STDERR_LEVELS = new Set(['warn', 'error']);

/**
 * Whether debug output was requested via the command line or environment.
 *
 * @param {object} [options]
 * @param {string[]} [options.argv] process.argv
 * @param {object} [options.env] process.env
 * @returns {boolean}
 */
function isVerbose(options = {}) {
  const { argv = process.argv, env = process.env } = options;
  if (Array.isArray(argv) && argv.includes(VERBOSE_FLAG)) {
    return true;
  }
  const value = env ? env[VERBOSE_ENV] : undefined;
  if (value === undefined || value === null) {
    return false;
  }
  const normalized = String(value).trim().toLowerCase();
  return normalized !== '' && normalized !== '0' && normalized !== 'false';
}

/**
 * Render one log line. Exported so the format is testable on its own.
 *
 * @param {string} level one of debug/info/warn/error
 * @param {string} component short prefix naming the emitting module
 * @param {unknown[]} args console.log-style arguments
 * @param {Date} when timestamp for the line
 * @returns {string}
 */
function formatLine(level, component, args, when) {
  const timestamp = when instanceof Date && !Number.isNaN(when.getTime())
    ? when.toISOString()
    : new Date().toISOString();
  const message = util.format(...args);
  return `${timestamp} [${level.toUpperCase()}] ${component}: ${message}`;
}

/**
 * Create a logger for one component.
 *
 * @param {string} component short prefix ('main', 'backend', 'ipc', ...)
 * @param {object} [options]
 * @param {boolean} [options.verbose] emit debug lines; defaults to isVerbose()
 * @param {(line: string) => void} [options.out] sink for debug/info (console.log)
 * @param {(line: string) => void} [options.err] sink for warn/error (console.error)
 * @param {() => Date} [options.now] clock
 * @returns {{debug: Function, info: Function, warn: Function, error: Function,
 *   component: string, verbose: boolean, child: (component: string) => object}}
 */
function createLogger(component, options = {}) {
  const {
    verbose = isVerbose(),
    out = (line) => console.log(line),
    err = (line) => console.error(line),
    now = () => new Date(),
  } = options;

  const name = typeof component === 'string' && component.trim()
    ? component.trim()
    : 'app';

  function emit(level, args) {
    if (level === 'debug' && !verbose) {
      return;
    }
    const line = formatLine(level, name, args, now());
    if (STDERR_LEVELS.has(level)) {
      err(line);
    } else {
      out(line);
    }
  }

  return {
    component: name,
    verbose,
    debug: (...args) => emit('debug', args),
    info: (...args) => emit('info', args),
    warn: (...args) => emit('warn', args),
    error: (...args) => emit('error', args),
    // A logger for a sub-component that shares this logger's sinks and
    // verbosity, so one injected logger can fan out to several prefixes.
    child: (childComponent) => createLogger(childComponent, { verbose, out, err, now }),
  };
}

module.exports = {
  LEVELS,
  VERBOSE_ENV,
  VERBOSE_FLAG,
  createLogger,
  formatLine,
  isVerbose,
};
