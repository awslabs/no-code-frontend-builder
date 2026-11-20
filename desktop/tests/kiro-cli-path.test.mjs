// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { describe, it, before, after } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const {
  LOOKUP_SCRIPT, findKiroCliViaLoginShell, loginShell, parseLookupOutput,
} = require('../kiro-cli-path.js');

const MARK = '__NCFB_KIRO_CLI__';
const posix = process.platform !== 'win32';

let dir;
let kiro;
before(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), 'ncfb-kiro-path-'));
  kiro = path.join(dir, 'kiro-cli');
  fs.writeFileSync(kiro, '#!/bin/sh\n');
  fs.chmodSync(kiro, 0o755);
});
after(() => fs.rmSync(dir, { recursive: true, force: true }));

const ran = stdout => () => ({ status: 0, stdout });

describe('parseLookupOutput', () => {
  it('reads the path between the markers and ignores profile noise', () => {
    assert.equal(parseLookupOutput(`Welcome!\n${MARK}/opt/x/kiro-cli${MARK}\nbye`), '/opt/x/kiro-cli');
  });
  it('uses the last marker pair', () => {
    assert.equal(parseLookupOutput(`${MARK}/a${MARK} ${MARK}/b${MARK}`), '/b');
  });
  it('returns null without markers or with nothing between them', () => {
    assert.equal(parseLookupOutput('no markers'), null);
    assert.equal(parseLookupOutput(`${MARK}${MARK}`), null);
    assert.equal(parseLookupOutput(undefined), null);
  });
});

describe('findKiroCliViaLoginShell', () => {
  it('asks a login shell first, with the constant script', () => {
    const calls = [];
    const run = (cmd, args, opts) => {
      calls.push({ cmd, args, opts });
      return { status: 0, stdout: `${MARK}${kiro}${MARK}` };
    };
    const found = findKiroCliViaLoginShell({ shell: '/bin/zsh', run, timeoutMs: 1234 });
    assert.deepEqual(found, { path: kiro, shell: '/bin/zsh', flags: '-lc' });
    assert.equal(calls.length, 1, 'the slow interactive shell is not started when the login shell answers');
    assert.equal(calls[0].cmd, '/bin/zsh');
    assert.deepEqual(calls[0].args, ['-lc', LOOKUP_SCRIPT]);
    assert.equal(calls[0].opts.timeout, 1234);
    assert.deepEqual(calls[0].opts.stdio, ['ignore', 'pipe', 'ignore']);
  });

  it('falls back to an interactive login shell when the login shell finds nothing', () => {
    const seen = [];
    const run = (cmd, args) => {
      seen.push(args[0]);
      return { status: 0, stdout: args[0] === '-ilc' ? `${MARK}${kiro}${MARK}` : `${MARK}${MARK}` };
    };
    assert.deepEqual(findKiroCliViaLoginShell({ shell: '/bin/zsh', run }), { path: kiro, shell: '/bin/zsh', flags: '-ilc' });
    assert.deepEqual(seen, ['-lc', '-ilc']);
  });

  it('does not start a second shell after the first times out', () => {
    let calls = 0;
    const run = () => { calls += 1; return { error: new Error('ETIMEDOUT') }; };
    assert.equal(findKiroCliViaLoginShell({ shell: '/bin/zsh', run }), null);
    assert.equal(calls, 1);
  });

  it('keeps the script free of variable data', () => {
    assert.equal(LOOKUP_SCRIPT, `printf '${MARK}%s${MARK}' "$(command -v kiro-cli)"`);
  });

  it('rejects answers that are not an absolute path to an executable', () => {
    const plain = path.join(dir, 'not-exec');
    fs.writeFileSync(plain, '');
    fs.chmodSync(plain, 0o644);
    for (const answer of ['kiro-cli', "alias kiro-cli='kiro'", plain, path.join(dir, 'missing'), dir]) {
      assert.equal(findKiroCliViaLoginShell({ shell: '/bin/zsh', run: ran(`${MARK}${answer}${MARK}`) }), null, answer);
    }
  });

  it('returns null when the shell fails, throws or finds nothing', () => {
    assert.equal(findKiroCliViaLoginShell({ shell: '/bin/zsh', run: () => ({ error: new Error('ETIMEDOUT') }) }), null);
    assert.equal(findKiroCliViaLoginShell({ shell: '/bin/zsh', run: () => { throw new Error('spawn'); } }), null);
    assert.equal(findKiroCliViaLoginShell({ shell: '/bin/zsh', run: ran(`${MARK}${MARK}`) }), null);
    assert.equal(findKiroCliViaLoginShell({ shell: null, run: ran(`${MARK}${kiro}${MARK}`) }), null);
  });

  it('runs a real shell and parses its output', { skip: !posix }, () => {
    // A stand-in shell that prints profile noise, then the marked answer.
    const fakeShell = path.join(dir, 'fake-shell');
    fs.writeFileSync(fakeShell, `#!/bin/sh\necho "motd: hello"\nprintf '${MARK}%s${MARK}' "${kiro}"\n`);
    fs.chmodSync(fakeShell, 0o755);
    assert.deepEqual(findKiroCliViaLoginShell({ shell: fakeShell }), { path: kiro, shell: fakeShell, flags: '-lc' });
  });

  it('gives up on a shell that hangs', { skip: !posix }, () => {
    const slowShell = path.join(dir, 'slow-shell');
    fs.writeFileSync(slowShell, '#!/bin/sh\nsleep 5\n');
    fs.chmodSync(slowShell, 0o755);
    const started = Date.now();
    assert.equal(findKiroCliViaLoginShell({ shell: slowShell, timeoutMs: 200 }), null);
    assert.ok(Date.now() - started < 3000, 'the timeout is honoured');
  });
});

describe('loginShell', () => {
  it('prefers an executable $SHELL', { skip: !posix }, () => {
    assert.equal(loginShell({ SHELL: '/bin/sh' }), '/bin/sh');
  });
  it('ignores a relative or missing $SHELL', { skip: !posix }, () => {
    const shell = loginShell({ SHELL: 'zsh' });
    assert.ok(shell === null || path.isAbsolute(shell));
    assert.notEqual(loginShell({ SHELL: '/no/such/shell' }), '/no/such/shell');
  });
});
