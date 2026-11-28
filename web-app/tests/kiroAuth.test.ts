// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { kiroAuthPrompt } from '../src/lib/kiroAuth.ts'

const missing = { installed: false, logged_in: false }
const signedOut = { installed: true, logged_in: false }

test('a retry while Kiro CLI is still missing says it is missing, not "still not signed in"', () => {
  const first = kiroAuthPrompt(missing, false)
  const retry = kiroAuthPrompt(missing, false, true)
  assert.equal(first.title, 'Kiro CLI Not Found')
  assert.match(first.description, /^Kiro CLI was not found\. Install it, then run "kiro-cli login" in a new terminal window/)
  assert.equal(retry.title, 'Kiro CLI Not Found')
  assert.match(retry.description, /^Kiro CLI still was not found\..*click "Check Again"\.$/)
  assert.doesNotMatch(retry.description, /signed in/)
})

test('absent, then installed but signed out, then signed in: each retry follows the new status', () => {
  // The same dialog is updated in place by every "Check Again".
  const steps = [kiroAuthPrompt(missing, false), kiroAuthPrompt(missing, false, true), kiroAuthPrompt(signedOut, false, true)]
  assert.deepEqual(steps.map(step => step.title), ['Kiro CLI Not Found', 'Kiro CLI Not Found', 'Kiro CLI Sign-in Required'])
  assert.equal(steps[2].description, 'Still not signed in. Open a terminal and run:  kiro-cli login — then click "Check Again".')
  // A signed-in status closes the dialog in App.tsx; the first signed-out
  // prompt keeps its original wording.
  assert.match(kiroAuthPrompt(signedOut, false).description, /isn't signed in\. Open a terminal and run: {2}kiro-cli login — then try again\.$/)
})

test('Windows wording points at WSL for both states', () => {
  assert.match(kiroAuthPrompt(missing, true, true).description, /not found inside WSL\. Install it in WSL, then run "kiro-cli login" in a new WSL terminal window/)
  assert.match(kiroAuthPrompt(signedOut, true, true).description, /Open a WSL terminal and run: {2}kiro-cli login/)
})
