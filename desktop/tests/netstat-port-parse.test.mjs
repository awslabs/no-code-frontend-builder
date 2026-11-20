// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// Windows orphan sweep must only target the exact listener.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { listeningPidsOnPort } = require('../backend-process.js');

const NETSTAT = [
  'Active Connections',
  '',
  '  Proto  Local Address          Foreign Address        State           PID',
  '  TCP    127.0.0.1:5050         0.0.0.0:0              LISTENING       4242',
  '  TCP    [::1]:5050             [::]:0                 LISTENING       4243',
  '  TCP    127.0.0.1:50501        0.0.0.0:0              LISTENING       1111',
  '  TCP    10.0.0.5:50502         93.184.216.34:443      ESTABLISHED     2222',
  '  TCP    10.0.0.5:61000         10.0.0.9:5050          ESTABLISHED     3333',
  '  TCP    127.0.0.1:5050         127.0.0.1:61001        ESTABLISHED     4242',
  '  TCP    127.0.0.1:15050        0.0.0.0:0              LISTENING       5555',
  '  UDP    0.0.0.0:5050           *:*                                    6666',
  '  TCP    0.0.0.0:5050           0.0.0.0:0              LISTENING       0',
].join('\r\n');

test('only exact-port TCP listeners are returned', () => {
  assert.deepEqual([...listeningPidsOnPort(NETSTAT, 5050)].sort(), ['4242', '4243']);
});

test('nothing listening yields an empty set', () => {
  assert.equal(listeningPidsOnPort('  TCP 1.2.3.4:80 0.0.0.0:0 LISTENING 9', 5050).size, 0);
  assert.equal(listeningPidsOnPort('', 5050).size, 0);
});
