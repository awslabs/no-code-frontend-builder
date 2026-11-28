// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

const path = require('path');

const LOOPBACK_HOSTS = new Set(['localhost', '127.0.0.1', '::1', '[::1]']);

function isLoopbackUrl(value) {
  try {
    const parsed = new URL(value);
    return ['http:', 'https:'].includes(parsed.protocol) && LOOPBACK_HOSTS.has(parsed.hostname);
  } catch {
    return false;
  }
}

function isTrustedMainFrame(frame, mainFrame) {
  return Boolean(frame && mainFrame && frame === mainFrame);
}

function isTrustedIpcSender(event, mainFrame) {
  return isTrustedMainFrame(event?.senderFrame, mainFrame);
}

function shouldAttachBackendAuth(details, mainFrame, port) {
  try {
    const parsed = new URL(details.url);
    // Exactly the address Flask binds. `localhost` or `[::1]` could reach a
    // different listener on the same port, which would receive the token.
    return isTrustedMainFrame(details.frame, mainFrame)
      && parsed.protocol === 'http:'
      && parsed.hostname === '127.0.0.1'
      && parsed.port === String(port)
      && parsed.pathname.startsWith('/api/');
  } catch {
    return false;
  }
}

// Permission policy for the default session. The app's own renderer (and
// only it) may enter HTML fullscreen for presentation mode and write text to
// the clipboard (navigator.clipboard.writeText, which Electron reports as
// 'clipboard-sanitized-write'; the code view's copy-path button uses it).
// Everything else — including clipboard reads, camera and microphone — is
// denied. The preview iframe hosts agent-authored and imported third-party
// code on a loopback origin, so it is granted nothing, and the generated UIs
// have no use for media devices.
const APP_ONLY_PERMISSIONS = new Set(['fullscreen', 'clipboard-sanitized-write']);

function isAllowedPermission(permission, requestingUrl, appUrl) {
  if (APP_ONLY_PERMISSIONS.has(permission)) {
    return typeof appUrl === 'string' && appUrl.length > 0 && requestingUrl === appUrl;
  }
  return false;
}

function isValidCaptureRect(rect, contentWidth, contentHeight) {
  if (!rect || !Number.isFinite(contentWidth) || !Number.isFinite(contentHeight)) {
    return false;
  }

  const values = [rect.x, rect.y, rect.width, rect.height];
  if (!values.every(Number.isFinite) || rect.x < 0 || rect.y < 0 || rect.width <= 0 || rect.height <= 0) {
    return false;
  }

  return rect.x + rect.width <= contentWidth && rect.y + rect.height <= contentHeight;
}

function isPathWithinDirectory(filePath, directory) {
  const relative = path.relative(path.resolve(directory), path.resolve(filePath));
  return relative === '' || (!relative.startsWith(`..${path.sep}`) && relative !== '..' && !path.isAbsolute(relative));
}

const CAPTURE_MAX_ROUTES = 50;
const CAPTURE_ROUTE_RE = /^\/[A-Za-z0-9._~!$&'()*+,;=:@%\/-]*$/;

/**
 * Validate a bulk capture request from the renderer before a hidden window
 * is allowed to load anything: loopback dev URL only, bounded route list of
 * absolute paths, sane viewport, known theme.
 */
function isValidCaptureRequest(req) {
  if (!req || typeof req !== 'object') return false;
  if (!isLoopbackUrl(req.devUrl)) return false;
  if (!Array.isArray(req.routes) || req.routes.length === 0 || req.routes.length > CAPTURE_MAX_ROUTES) return false;
  for (const route of req.routes) {
    if (typeof route !== 'string' || route.length > 200 || !CAPTURE_ROUTE_RE.test(route) || route.includes('//')) {
      return false;
    }
  }
  const { width, height, theme } = req;
  if (!Number.isInteger(width) || !Number.isInteger(height)) return false;
  if (width < 320 || width > 3840 || height < 320 || height > 4000) return false;
  if (theme !== undefined && theme !== null && theme !== 'light' && theme !== 'dark') return false;
  return true;
}

/** True when a hidden capture window may navigate to `url` (same loopback origin as the dev server). */
function isAllowedCaptureNavigation(url, devUrl) {
  try {
    return isLoopbackUrl(url) && new URL(url).origin === new URL(devUrl).origin;
  } catch {
    return false;
  }
}

/**
 * BrowserWindow options for the hidden capture window: isolated session
 * partition, sandboxed, no preload, no node, offscreen. Kept here so the
 * posture is unit-testable without Electron.
 */
function captureWindowOptions(partition, width, height) {
  return {
    show: false,
    width,
    height,
    backgroundColor: '#ffffff',
    webPreferences: {
      partition,
      sandbox: true,
      contextIsolation: true,
      nodeIntegration: false,
      webviewTag: false,
      offscreen: true,
      devTools: false,
    },
  };
}

/**
 * Deny every permission on a capture window's session. The default-session
 * policy (main.js) does not cover the per-job `pdf:`/`img:`/`capture:`
 * partitions, and Electron approves an unhandled request by default, so
 * each partition needs its own handlers.
 */
function denyAllSessionPermissions(ses) {
  ses.setPermissionRequestHandler((_wc, _permission, callback) => callback(false));
  ses.setPermissionCheckHandler(() => false);
  if (typeof ses.setDisplayMediaRequestHandler === 'function') {
    ses.setDisplayMediaRequestHandler((_request, callback) => callback({}));
  }
}

/**
 * Arguments for running a PowerShell command without staging a script file.
 *
 * `-EncodedCommand` takes the command as base64 of UTF-16LE, so nothing
 * executable is written to disk — there is no fixed-name .ps1 in %TEMP% for a
 * same-user process to swap between write and spawn — and no
 * `-ExecutionPolicy Bypass`, which only governs script files, is needed.
 */
function powershellEncodedCommandArgs(command) {
  if (typeof command !== 'string' || command.length === 0) {
    throw new TypeError('PowerShell command must be a non-empty string');
  }
  const encoded = Buffer.from(command, 'utf16le').toString('base64');
  return ['-NoProfile', '-NonInteractive', '-EncodedCommand', encoded];
}

module.exports = {
  captureWindowOptions,
  denyAllSessionPermissions,
  powershellEncodedCommandArgs,
  isAllowedCaptureNavigation,
  isValidCaptureRequest,
  isAllowedPermission,
  isLoopbackUrl,
  isPathWithinDirectory,
  isTrustedIpcSender,
  isValidCaptureRect,
  shouldAttachBackendAuth,
};
