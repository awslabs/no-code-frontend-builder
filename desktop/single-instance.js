// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Allow one running copy of the app.
 *
 * The backend listens on a fixed port (5050) and startup frees that port
 * (killOrphanedProcesses), so a second copy used to kill the first copy's
 * backend and start its own with a new API token; every request from the
 * first window then failed. macOS coalesces a second launch into the running
 * app, but Windows starts a second process.
 *
 * Returns true when this process holds the lock. The caller must quit and
 * skip all startup and shutdown work otherwise. A later launch focuses the
 * existing window instead.
 *
 * @param {Electron.App} app
 * @param {() => Electron.BrowserWindow | null | undefined} getWindow
 * @returns {boolean}
 */
function claimSingleInstance(app, getWindow) {
  if (!app.requestSingleInstanceLock()) return false;
  app.on('second-instance', () => {
    const win = getWindow();
    if (!win || win.isDestroyed()) return;
    if (win.isMinimized()) win.restore();
    win.show();
    win.focus();
  });
  return true;
}

module.exports = { claimSingleInstance };
