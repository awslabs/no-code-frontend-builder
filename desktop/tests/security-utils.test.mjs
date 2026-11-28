// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const {
  captureWindowOptions,
  powershellEncodedCommandArgs,
  isAllowedCaptureNavigation,
  isValidCaptureRequest,
  isAllowedPermission,
  isLoopbackUrl,
  isPathWithinDirectory,
  isTrustedIpcSender,
  isValidCaptureRect,
  shouldAttachBackendAuth,
} = require('../security-utils.js');

describe('desktop security utilities', () => {
  it('does not install mutable Python dependencies at application startup', () => {
    const currentDir = path.dirname(fileURLToPath(import.meta.url));
    const mainSource = fs.readFileSync(path.join(currentDir, '..', 'main.js'), 'utf8');

    assert.doesNotMatch(mainSource, /ensurePythonDeps/);
    assert.doesNotMatch(mainSource, /pip install/);
  });

  it('injects backend credentials only for the main frame and loopback API', () => {
    const mainFrame = {};
    assert.equal(shouldAttachBackendAuth({
      frame: mainFrame,
      url: 'http://127.0.0.1:5050/api/projects',
    }, mainFrame, 5050), true);
    assert.equal(shouldAttachBackendAuth({
      frame: {},
      url: 'http://127.0.0.1:5050/api/projects',
    }, mainFrame, 5050), false);
    assert.equal(shouldAttachBackendAuth({
      frame: mainFrame,
      url: 'https://example.com/api/projects',
    }, mainFrame, 5050), false);
    // Only the address Flask binds: a squatter on [::1]:5050 (reachable via
    // `localhost`) must never receive the token.
    for (const url of ['http://localhost:5050/api/projects', 'http://[::1]:5050/api/projects',
      'https://127.0.0.1:5050/api/projects', 'http://127.0.0.1:5051/api/projects',
      'http://127.0.0.1:5050/other']) {
      assert.equal(shouldAttachBackendAuth({ frame: mainFrame, url }, mainFrame, 5050), false, url);
    }
  });

  it('denies camera and microphone to every origin, including loopback previews', () => {
    const appUrl = 'file:///Applications/App.app/Contents/Resources/app/web-app/index.html';
    for (const permission of ['media', 'camera', 'microphone']) {
      assert.equal(isAllowedPermission(permission, 'http://127.0.0.1:5173', appUrl), false);
      assert.equal(isAllowedPermission(permission, 'http://localhost:5173', appUrl), false);
      assert.equal(isAllowedPermission(permission, appUrl, appUrl), false);
      assert.equal(isAllowedPermission(permission, 'https://example.com', appUrl), false);
    }
    assert.equal(isAllowedPermission('geolocation', 'http://localhost:5173', appUrl), false);
  });

  it('lets only the app renderer enter HTML fullscreen for presentation mode', () => {
    const appUrl = 'file:///Applications/App.app/Contents/Resources/app/web-app/index.html';
    assert.equal(isAllowedPermission('fullscreen', appUrl, appUrl), true);
    assert.equal(isAllowedPermission('fullscreen', 'http://127.0.0.1:5173/', appUrl), false);
    assert.equal(isAllowedPermission('fullscreen', 'file:///tmp/other.html', appUrl), false);
    assert.equal(isAllowedPermission('fullscreen', appUrl, ''), false);
    assert.equal(isAllowedPermission('camera', 'http://127.0.0.1:5173', appUrl), false);
    assert.equal(isAllowedPermission('geolocation', appUrl, appUrl), false);
  });

  it('lets only the app renderer write to the clipboard, and nobody read it', () => {
    const appUrl = 'file:///Applications/App.app/Contents/Resources/app/web-app/index.html';
    assert.equal(isAllowedPermission('clipboard-sanitized-write', appUrl, appUrl), true);
    // The preview iframe runs agent-authored code on a loopback origin.
    assert.equal(isAllowedPermission('clipboard-sanitized-write', 'http://127.0.0.1:5173/', appUrl), false);
    assert.equal(isAllowedPermission('clipboard-sanitized-write', 'http://localhost:3300/shop', appUrl), false);
    assert.equal(isAllowedPermission('clipboard-sanitized-write', 'file:///tmp/other.html', appUrl), false);
    assert.equal(isAllowedPermission('clipboard-sanitized-write', appUrl, ''), false);
    assert.equal(isAllowedPermission('clipboard-read', appUrl, appUrl), false);
    assert.equal(isAllowedPermission('clipboard-read', 'http://127.0.0.1:5173/', appUrl), false);
  });

  it('limits popups to loopback preview URLs', () => {
    assert.equal(isLoopbackUrl('http://localhost:4173'), true);
    assert.equal(isLoopbackUrl('http://127.0.0.1:4173'), true);
    assert.equal(isLoopbackUrl('https://example.com'), false);
  });

  it('accepts IPC only from the main renderer frame', () => {
    const mainFrame = {};
    assert.equal(isTrustedIpcSender({ senderFrame: mainFrame }, mainFrame), true);
    assert.equal(isTrustedIpcSender({ senderFrame: {} }, mainFrame), false);
  });

  it('validates screenshot crop bounds and project file locations', () => {
    assert.equal(isValidCaptureRect({ x: 10, y: 20, width: 400, height: 300 }, 1000, 800), true);
    assert.equal(isValidCaptureRect({ x: -1, y: 20, width: 400, height: 300 }, 1000, 800), false);
    assert.equal(isValidCaptureRect({ x: 900, y: 20, width: 200, height: 300 }, 1000, 800), false);
    assert.equal(isPathWithinDirectory('/projects/example/src/App.tsx', '/projects'), true);
    assert.equal(isPathWithinDirectory('/projects-other/App.tsx', '/projects'), false);
  });

  it('validates bulk capture requests strictly', () => {
    const ok = { devUrl: 'http://localhost:5173', routes: ['/', '/orders', '/orders/:id'], width: 1440, height: 900, theme: 'dark' };
    assert.equal(isValidCaptureRequest(ok), true);
    assert.equal(isValidCaptureRequest({ ...ok, devUrl: 'https://example.com' }), false);
    assert.equal(isValidCaptureRequest({ ...ok, routes: [] }), false);
    assert.equal(isValidCaptureRequest({ ...ok, routes: ['orders'] }), false);
    assert.equal(isValidCaptureRequest({ ...ok, routes: ['//evil.com'] }), false);
    assert.equal(isValidCaptureRequest({ ...ok, routes: ['/a b'] }), false);
    assert.equal(isValidCaptureRequest({ ...ok, routes: Array.from({ length: 51 }, (_, i) => `/${i}`) }), false);
    assert.equal(isValidCaptureRequest({ ...ok, width: 100 }), false);
    assert.equal(isValidCaptureRequest({ ...ok, height: 900.5 }), false);
    assert.equal(isValidCaptureRequest({ ...ok, theme: 'sepia' }), false);
    assert.equal(isValidCaptureRequest(null), false);
  });

  it('only lets the capture window navigate within the dev server origin', () => {
    assert.equal(isAllowedCaptureNavigation('http://localhost:5173/orders', 'http://localhost:5173'), true);
    assert.equal(isAllowedCaptureNavigation('http://localhost:5174/', 'http://localhost:5173'), false);
    assert.equal(isAllowedCaptureNavigation('https://example.com/', 'http://localhost:5173'), false);
    assert.equal(isAllowedCaptureNavigation('file:///etc/passwd', 'http://localhost:5173'), false);
  });

  it('builds a sandboxed, isolated, preload-free capture window', () => {
    const opts = captureWindowOptions('capture:abc', 1440, 900);
    assert.equal(opts.show, false);
    assert.equal(opts.webPreferences.partition, 'capture:abc');
    assert.equal(opts.webPreferences.sandbox, true);
    assert.equal(opts.webPreferences.contextIsolation, true);
    assert.equal(opts.webPreferences.nodeIntegration, false);
    assert.equal(opts.webPreferences.devTools, false);
    assert.equal('preload' in opts.webPreferences, false);
  });
  it('passes PowerShell commands inline as -EncodedCommand, never via a script file', () => {
    // Regression: the WSL setup wizard staged a fixed-name .ps1 in
    // %TEMP% and ran it with -ExecutionPolicy Bypass (TOCTOU to UAC elevation).
    const command = 'Write-Host "héllo"; wsl --install';
    const args = powershellEncodedCommandArgs(command);
    assert.deepEqual(args.slice(0, 3), ['-NoProfile', '-NonInteractive', '-EncodedCommand']);
    assert.equal(args.length, 4);
    assert.ok(!args.includes('-File'));
    assert.ok(!args.includes('-ExecutionPolicy'));
    // PowerShell decodes -EncodedCommand as base64 of UTF-16LE.
    assert.equal(Buffer.from(args[3], 'base64').toString('utf16le'), command);
    assert.throws(() => powershellEncodedCommandArgs(''), TypeError);
    assert.throws(() => powershellEncodedCommandArgs(undefined), TypeError);
  });

});
