// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const {
  LEVELS,
  VERBOSE_ENV,
  VERBOSE_FLAG,
  createLogger,
  formatLine,
  isVerbose,
} = require('../logger.js');

// Deterministic clock and capturing sinks so every assertion is on exact
// bytes. Nothing here touches the real console.
const FIXED = new Date('2026-09-25T23:16:44.576Z');
const FIXED_ISO = '2026-09-25T23:16:44.576Z';

function capture(overrides = {}) {
  const out = [];
  const err = [];
  const log = createLogger(overrides.component ?? 'test', {
    verbose: false,
    out: (line) => out.push(line),
    err: (line) => err.push(line),
    now: () => FIXED,
    ...overrides,
  });
  return { log, out, err };
}

// ---------------------------------------------------------------------------
// Verbosity detection
// ---------------------------------------------------------------------------

describe('isVerbose', () => {
  it('is off when neither the flag nor the variable is present', () => {
    assert.equal(isVerbose({ argv: ['electron', '.'], env: {} }), false);
  });

  it('is on when --verbose is anywhere in argv', () => {
    assert.equal(VERBOSE_FLAG, '--verbose');
    assert.equal(isVerbose({ argv: ['electron', '.', '--verbose'], env: {} }), true);
    assert.equal(isVerbose({ argv: ['/Applications/App', '--verbose', 'x'], env: {} }), true);
  });

  it('is on for a truthy NO_CODE_FRONTEND_BUILDER_VERBOSE and off for empty/0/false', () => {
    assert.equal(VERBOSE_ENV, 'NO_CODE_FRONTEND_BUILDER_VERBOSE');
    for (const value of ['1', 'true', 'yes', 'TRUE', ' 1 ']) {
      assert.equal(isVerbose({ argv: [], env: { [VERBOSE_ENV]: value } }), true, `value ${JSON.stringify(value)}`);
    }
    for (const value of ['', '0', 'false', 'FALSE', '  ']) {
      assert.equal(isVerbose({ argv: [], env: { [VERBOSE_ENV]: value } }), false, `value ${JSON.stringify(value)}`);
    }
  });

  it('ignores unrelated variables and a missing env object', () => {
    assert.equal(isVerbose({ argv: [], env: { VERBOSE: '1', DEBUG: '*' } }), false);
    assert.equal(isVerbose({ argv: [], env: undefined }), false);
  });
});

// ---------------------------------------------------------------------------
// Level gating
// ---------------------------------------------------------------------------

describe('level gating', () => {
  it('exposes ordered numeric levels', () => {
    assert.ok(LEVELS.debug < LEVELS.info);
    assert.ok(LEVELS.info < LEVELS.warn);
    assert.ok(LEVELS.warn < LEVELS.error);
  });

  it('drops debug lines by default and emits the other three', () => {
    const { log, out, err } = capture();
    log.debug('quiet');
    log.info('one');
    log.warn('two');
    log.error('three');
    assert.equal(out.length, 1, 'only info reached the out stream');
    assert.equal(err.length, 2);
    assert.ok(!out.some((l) => l.includes('quiet')));
  });

  it('emits debug lines when verbose is set', () => {
    const { log, out } = capture({ verbose: true });
    log.debug('loud');
    log.info('one');
    assert.equal(out.length, 2);
    assert.equal(out[0], `${FIXED_ISO} [DEBUG] test: loud`);
  });

  it('defaults verbosity from argv/env when none is injected', () => {
    // Guard both branches of the default so a regression in the production
    // default (not just the injected override) is caught.
    const saved = process.env[VERBOSE_ENV];
    try {
      delete process.env[VERBOSE_ENV];
      const quiet = createLogger('x', { out() {}, err() {} });
      assert.equal(quiet.verbose, process.argv.includes(VERBOSE_FLAG));
      process.env[VERBOSE_ENV] = '1';
      const loud = createLogger('x', { out() {}, err() {} });
      assert.equal(loud.verbose, true);
    } finally {
      if (saved === undefined) delete process.env[VERBOSE_ENV];
      else process.env[VERBOSE_ENV] = saved;
    }
  });
});

// ---------------------------------------------------------------------------
// Stream routing
// ---------------------------------------------------------------------------

describe('stream routing', () => {
  it('sends debug and info to the out sink only', () => {
    const { log, out, err } = capture({ verbose: true });
    log.debug('d');
    log.info('i');
    assert.deepEqual(out, [
      `${FIXED_ISO} [DEBUG] test: d`,
      `${FIXED_ISO} [INFO] test: i`,
    ]);
    assert.deepEqual(err, []);
  });

  it('sends warn and error to the err sink only', () => {
    const { log, out, err } = capture();
    log.warn('w');
    log.error('e');
    assert.deepEqual(err, [
      `${FIXED_ISO} [WARN] test: w`,
      `${FIXED_ISO} [ERROR] test: e`,
    ]);
    assert.deepEqual(out, []);
  });

  it('uses console.log and console.error as the production sinks', () => {
    const origLog = console.log;
    const origErr = console.error;
    const logged = [];
    const errored = [];
    console.log = (line) => logged.push(line);
    console.error = (line) => errored.push(line);
    try {
      const log = createLogger('prod', { verbose: false, now: () => FIXED });
      log.info('to stdout');
      log.warn('to stderr');
    } finally {
      console.log = origLog;
      console.error = origErr;
    }
    assert.deepEqual(logged, [`${FIXED_ISO} [INFO] prod: to stdout`]);
    assert.deepEqual(errored, [`${FIXED_ISO} [WARN] prod: to stderr`]);
  });
});

// ---------------------------------------------------------------------------
// Line format
// ---------------------------------------------------------------------------

describe('line format', () => {
  it('is "<ISO timestamp> [LEVEL] <component>: <message>" on one line', () => {
    const line = formatLine('info', 'backend', ['Flask is ready'], FIXED);
    assert.equal(line, `${FIXED_ISO} [INFO] backend: Flask is ready`);
    assert.match(line, /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z \[(DEBUG|INFO|WARN|ERROR)\] [a-z]+: /);
  });

  it('upper-cases the level tag and keeps the component as given', () => {
    assert.equal(formatLine('warn', 'ipc', ['x'], FIXED), `${FIXED_ISO} [WARN] ipc: x`);
    assert.equal(formatLine('error', 'main', ['x'], FIXED), `${FIXED_ISO} [ERROR] main: x`);
  });

  it('joins multiple arguments with a space, as console.log does', () => {
    const { log, out } = capture();
    log.info('Python:', '/bundled/python/bin/python3');
    assert.equal(out[0], `${FIXED_ISO} [INFO] test: Python: /bundled/python/bin/python3`);
  });

  it('keeps the message text intact, including template output', () => {
    const port = 5050;
    const { log, out } = capture();
    log.info(`Checking for orphaned processes on port ${port}...`);
    assert.ok(out[0].endsWith(': Checking for orphaned processes on port 5050...'));
  });

  it('falls back to a valid timestamp when the clock returns garbage', () => {
    const line = formatLine('info', 'x', ['m'], new Date('nope'));
    assert.match(line, /^\d{4}-\d{2}-\d{2}T/);
  });

  it('uses "app" for a missing or blank component', () => {
    assert.equal(createLogger('', { out() {}, err() {} }).component, 'app');
    assert.equal(createLogger(undefined, { out() {}, err() {} }).component, 'app');
    assert.equal(createLogger('  ipc ', { out() {}, err() {} }).component, 'ipc');
  });
});

// ---------------------------------------------------------------------------
// Non-string arguments
// ---------------------------------------------------------------------------

describe('non-string arguments', () => {
  it('formats an Error with its message and stack instead of throwing', () => {
    const { log, err } = capture();
    const boom = new Error('spawn ENOENT');
    assert.doesNotThrow(() => log.error('Failed to start Flask:', boom));
    assert.equal(err.length, 1);
    assert.ok(err[0].startsWith(`${FIXED_ISO} [ERROR] test: Failed to start Flask: Error: spawn ENOENT`), err[0]);
  });

  it('formats objects, numbers, null, undefined and no arguments at all', () => {
    const { log, out } = capture();
    assert.doesNotThrow(() => {
      log.info({ a: 1, b: [2, 3] });
      log.info(42, null, undefined, true);
      log.info();
      log.info(Symbol('s'));
    });
    assert.equal(out.length, 4);
    assert.equal(out[0], `${FIXED_ISO} [INFO] test: { a: 1, b: [ 2, 3 ] }`);
    assert.equal(out[1], `${FIXED_ISO} [INFO] test: 42 null undefined true`);
    assert.equal(out[2], `${FIXED_ISO} [INFO] test: `);
    assert.equal(out[3], `${FIXED_ISO} [INFO] test: Symbol(s)`);
  });

  it('does not throw on a circular object', () => {
    const { log, out } = capture();
    const loop = { name: 'loop' };
    loop.self = loop;
    assert.doesNotThrow(() => log.info('circular:', loop));
    assert.ok(out[0].includes('<ref *1>') || out[0].includes('[Circular'));
  });
});

// ---------------------------------------------------------------------------
// Child loggers
// ---------------------------------------------------------------------------

describe('child loggers', () => {
  it('share sinks, clock and verbosity but use their own prefix', () => {
    const { log, out, err } = capture({ verbose: true });
    const flask = log.child('flask');
    flask.debug('d');
    flask.error('e');
    assert.deepEqual(out, [`${FIXED_ISO} [DEBUG] flask: d`]);
    assert.deepEqual(err, [`${FIXED_ISO} [ERROR] flask: e`]);
    assert.equal(flask.verbose, true);
  });
});
