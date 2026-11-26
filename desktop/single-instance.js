// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Allow one running copy of the app.
 *
 * The backend listens on a fixed port (5050), so two copies cannot both run
 * it, and a second copy's quit handlers would stop the first copy's project
 * dev servers. (Startup used to free the port by killing its listener, so a
 * second copy killed the first copy's backend outright.) macOS coalesces a
 * second launch into the running app, but Windows starts a second process.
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
