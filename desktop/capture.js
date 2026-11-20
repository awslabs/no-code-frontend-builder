// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Bulk page capture: a hidden, sandboxed BrowserWindow visits every route of
 * the running preview and returns a PNG plus any uncaught errors per route.
 *
 * Electron modules are injected so the loop can be driven outside the main
 * process, and the pure helpers are covered by unit tests.
 */

const { captureWindowOptions, denyAllSessionPermissions, isAllowedCaptureNavigation } = require('./security-utils');

const CAPTURE_SETTLE_MS = 800;
const CAPTURE_ROUTE_TIMEOUT_MS = 15000;
const MAX_ERRORS_PER_ROUTE = 20;

/**
 * JavaScript to run in a captured page so it renders in the requested colour
 * scheme, or '' when no scheme was requested (capture whatever the app
 * defaults to).
 *
 * This mirrors applyTheme() in template/frontend-template/ncfb-inspector.client.js
 * — the contract generated apps are built against. Toggling only the `dark`
 * class is NOT enough: Chakra reads data-theme and a body class, Cloudscape
 * reads a body class, and form controls need colorScheme. It also has to
 * handle 'light' explicitly rather than treating it as "do nothing", because
 * a project whose theme_mode is dark ships `class="dark"` in its index.html —
 * so a light capture of that project has to actively remove it.
 *
 * Keep this in step with applyTheme(). Returning a string (rather than
 * executing here) is what makes it unit-testable without Electron.
 */
function themeScript(mode) {
  if (mode !== 'dark' && mode !== 'light') return '';
  const dark = mode === 'dark';
  return [
    "(function(){var h=document.documentElement;",
    `h.classList.toggle('dark',${dark});`,
    `h.setAttribute('data-theme','${mode}');`,
    `h.style.colorScheme='${mode}';`,
    'if(document.body){',
    `document.body.classList.toggle('awsui-dark-mode',${dark});`,
    `document.body.classList.toggle('chakra-ui-dark',${dark});`,
    `document.body.classList.toggle('chakra-ui-light',${!dark});`,
    '}})();',
  ].join('');
}

function waitForLoad(webContents, timeoutMs) {
  return new Promise((resolve) => {
    let done = false;
    const finish = (ok) => { if (!done) { done = true; cleanup(); resolve(ok); } };
    const onLoad = () => finish(true);
    // A failing subframe (blocked/unreachable iframe inside the generated
    // page) or an aborted in-page redirect (ERR_ABORTED, -3) must not fail
    // the whole route — only a main-frame load failure does.
    const onFail = (_e, errorCode, _desc, _url, isMainFrame) => {
      if (isMainFrame === false || errorCode === -3) return;
      finish(false);
    };
    const timer = setTimeout(() => finish(false), timeoutMs);
    const cleanup = () => {
      clearTimeout(timer);
      webContents.removeListener('did-finish-load', onLoad);
      webContents.removeListener('did-fail-load', onFail);
    };
    webContents.once('did-finish-load', onLoad);
    webContents.on('did-fail-load', onFail);
  });
}

// Chromium logs uncaught exceptions and unhandled rejections to the console as
// "Uncaught …" — the same two sources the in-preview error badge captures.
function parseUncaughtConsoleMessage(message, sourceId, line, devUrl) {
  if (typeof message !== 'string' || !message.startsWith('Uncaught ')) return null;
  const isPromise = message.startsWith('Uncaught (in promise)');
  let source = typeof sourceId === 'string' ? sourceId : '';
  try {
    const parsed = new URL(source);
    if (parsed.origin === new URL(devUrl).origin) source = parsed.pathname.replace(/^\//, '').replace(/\?.*$/, '');
  } catch { /* keep as-is */ }
  return {
    kind: isPromise ? 'unhandledrejection' : 'error',
    message: message.replace(/^Uncaught (\(in promise\) )?/, '').slice(0, 500),
    source,
    line: Number.isFinite(line) ? line : null,
  };
}

/**
 * @param {{BrowserWindow, session, crypto}} electron injected modules
 * @param {{devUrl, routes, width, height, theme}} req already validated
 * @param {(progress) => void} onProgress
 * @param {() => boolean} isCancelled
 */
async function runCapture({ BrowserWindow, session, crypto }, req, onProgress, isCancelled) {
  const { devUrl, routes, width, height, theme } = req;
  const partition = `capture:${crypto.randomBytes(8).toString('hex')}`;
  const win = new BrowserWindow(captureWindowOptions(partition, width, height));
  const wc = win.webContents;

  // Never leave the dev server origin, never open windows, never grant permissions.
  wc.on('will-navigate', (e, url) => { if (!isAllowedCaptureNavigation(url, devUrl)) e.preventDefault(); });
  wc.setWindowOpenHandler(() => ({ action: 'deny' }));
  denyAllSessionPermissions(wc.session);

  const results = [];
  let cancelled = false;
  try {
    for (let i = 0; i < routes.length; i++) {
      if (isCancelled()) { cancelled = true; break; }
      const route = routes[i];
      onProgress({ index: i, total: routes.length, route });
      const errors = [];
      const onConsole = (e) => {
        // Electron ≥32: payload lives on the event object (positional args are deprecated).
        const parsed = parseUncaughtConsoleMessage(e.message, e.sourceId, e.lineNumber, devUrl);
        if (parsed && errors.length < MAX_ERRORS_PER_ROUTE) errors.push(parsed);
      };
      wc.on('console-message', onConsole);
      let png = null;
      let error = null;
      try {
        const target = new URL(route, devUrl).toString();
        const loadP = waitForLoad(wc, CAPTURE_ROUTE_TIMEOUT_MS);
        wc.loadURL(target).catch(() => {});
        const loaded = await loadP;
        if (!loaded) {
          error = 'Page did not load';
        } else {
          const script = themeScript(theme);
          if (script) {
            await wc.executeJavaScript(script, true).catch(() => {});
            // JS-configured libraries (MUI, Ant Design) re-render
            // asynchronously after the class flips, so the settle delay below
            // is what keeps them out of the screenshot mid-transition.
          }
          await new Promise((r) => setTimeout(r, CAPTURE_SETTLE_MS));
          const image = await wc.capturePage();
          png = image.toPNG().toString('base64');
        }
      } catch (err) {
        error = err && err.message ? err.message : String(err);
      } finally {
        wc.removeListener('console-message', onConsole);
      }
      results.push({ route, png, error, errors });
    }
  } finally {
    try { win.destroy(); } catch { /* already gone */ }
    try { await session.fromPartition(partition).clearStorageData(); } catch { /* best effort */ }
  }
  return { success: true, cancelled, results };
}

module.exports = { runCapture, parseUncaughtConsoleMessage, waitForLoad, themeScript, CAPTURE_SETTLE_MS, CAPTURE_ROUTE_TIMEOUT_MS };
