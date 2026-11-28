// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

const crypto = require('crypto');
const fs = require('fs');
const os = require('os');
const path = require('path');
const { createLogger } = require('./logger');

// The folder picker's note before an import. Picking a folder starts Kiro's
// analysis right away, so this is the first place to say what import means.
const IMPORT_TRUST_MESSAGE = "Import only projects you trust. Analysis sends project content to "
  + "Kiro, and installs, previews and Kiro's commands run with your Mac account's access.";

/**
 * Renderer-facing IPC surface, extracted verbatim from main.js. Channel names
 * are load-bearing: preload.js invokes them by string, so a drifted name
 * silently breaks the renderer. tests/ipc-handlers.test.mjs asserts the exact
 * set.
 *
 * Every handler validates its sender (and, where applicable, its payload)
 * through security-utils before acting; the validators themselves are the
 * shared production functions, injected only so tests can also observe them.
 * Electron pieces (ipcMain, dialog, shell, Notification, BrowserWindow,
 * screen, session) and the window/frame/paths accessors are supplied by
 * main.js; the remaining dependencies default to their production values so
 * the module is testable under plain `node --test`.
 */

/**
 * Register all renderer IPC channels.
 *
 * @param {object} deps
 * @param {object} deps.ipcMain Electron ipcMain
 * @param {object} deps.dialog Electron dialog
 * @param {object} deps.shell Electron shell
 * @param {Function} deps.Notification Electron Notification class
 * @param {Function} deps.BrowserWindow Electron BrowserWindow class
 * @param {object} deps.screen Electron screen
 * @param {object} deps.session Electron session (for capture partitions)
 * @param {() => object|null} deps.getMainWindow main window accessor
 * @param {() => object|undefined} deps.getMainFrame main frame accessor for sender validation
 * @param {() => string} deps.getProjectsDir projects directory (show-in-folder containment)
 * @param {Function} [deps.runCapture] bulk capture loop
 * @param {object} [deps.security] security-utils module
 * @param {object} [deps.fsModule] fs
 * @param {object} [deps.osModule] os
 * @param {object} [deps.cryptoModule] crypto
 * @param {string} [deps.platform] process.platform value
 * @param {(ms: number) => Promise<void>} [deps.delay] render settle delay
 * @param {object} [deps.logger] levelled logger (see logger.js); tests inject a capturing one
 */
function registerIpcHandlers(deps) {
  const {
    ipcMain,
    dialog,
    shell,
    Notification,
    BrowserWindow,
    screen,
    session,
    getMainWindow,
    getMainFrame,
    getProjectsDir,
    runCapture = require('./capture').runCapture,
    security = require('./security-utils'),
    fsModule = fs,
    osModule = os,
    cryptoModule = crypto,
    platform = process.platform,
    delay = (ms) => new Promise((r) => setTimeout(r, ms)),
    logger = createLogger('ipc'),
  } = deps;

  const {
    captureWindowOptions,
    isPathWithinDirectory,
    isTrustedIpcSender,
    isValidCaptureRect,
    isValidCaptureRequest,
  } = security;

  function isTrustedRendererEvent(event) {
    return isTrustedIpcSender(event, getMainFrame());
  }

  // Handle folder selection dialog
  ipcMain.handle('select-folder', async (event) => {
    if (!isTrustedRendererEvent(event)) {
      return null;
    }

    const result = await dialog.showOpenDialog(getMainWindow(), {
      properties: ['openDirectory'],
      title: 'Select Project Folder',
      buttonLabel: 'Import Project',
      // Shown above the folder list on macOS, where import is available.
      // Analysis starts as soon as a folder is picked.
      message: IMPORT_TRUST_MESSAGE,
    });

    if (result.canceled || result.filePaths.length === 0) {
      return null;
    }

    return result.filePaths[0];
  });

  // Show file/folder in system file manager
  ipcMain.handle('show-in-folder', async (event, filePath) => {
    if (!isTrustedRendererEvent(event) || typeof filePath !== 'string'
        || !isPathWithinDirectory(filePath, getProjectsDir())) {
      return false;
    }

    shell.showItemInFolder(path.resolve(filePath));
    return true;
  });

  // Show native OS notification
  ipcMain.handle('show-notification', async (event, { title, body }) => {
    if (!isTrustedRendererEvent(event) || typeof title !== 'string' || typeof body !== 'string') {
      return false;
    }

    if (!Notification.isSupported()) {
      logger.warn('Notifications not supported on this system');
      return false;
    }

    const notification = new Notification({
      title: title.slice(0, 200) || 'No-Code Frontend Builder',
      body: body.slice(0, 1000) || 'Task complete!',
      silent: false
    });

    notification.on('click', () => {
      // Bring the app window to focus when notification is clicked
      const mainWindow = getMainWindow();
      if (mainWindow) {
        if (mainWindow.isMinimized()) mainWindow.restore();
        mainWindow.focus();
      }
    });

    notification.show();
    return true;
  });

  // Capture screenshot of the preview iframe area
  ipcMain.handle('capture-screenshot', async (event, iframeRect) => {
    try {
      if (!isTrustedRendererEvent(event)) {
        return null;
      }

      const senderWindow = BrowserWindow.fromWebContents(event.sender);
      if (!senderWindow) return null;

      const [contentWidth, contentHeight] = senderWindow.getContentSize();
      if (iframeRect && !isValidCaptureRect(iframeRect, contentWidth, contentHeight)) {
        return null;
      }

      const fullImage = await senderWindow.webContents.capturePage();

      const rect = iframeRect;
      if (rect && rect.x != null) {
        const scaleFactor = senderWindow.webContents.getZoomFactor() * (platform === 'darwin' ? 2 : 1);
        const cropped = fullImage.crop({
          x: Math.round(rect.x * scaleFactor),
          y: Math.round(rect.y * scaleFactor),
          width: Math.round(rect.width * scaleFactor),
          height: Math.round(rect.height * scaleFactor),
        });
        return cropped.toDataURL();
      }

      return fullImage.toDataURL();
    } catch (error) {
      logger.error('Screenshot capture failed:', error);
      return null;
    }
  });

  ipcMain.handle('get-window-size', async (event) => {
    if (!isTrustedRendererEvent(event)) return null;
    const win = BrowserWindow.fromWebContents(event.sender);
    if (!win) return null;
    const [width, height] = win.getSize();
    const { width: screenW, height: screenH } = screen.getPrimaryDisplay().workAreaSize;
    return { width, height, screenWidth: screenW, screenHeight: screenH };
  });

  ipcMain.handle('resize-window', async (event) => {
    if (!isTrustedRendererEvent(event)) return false;
    const win = BrowserWindow.fromWebContents(event.sender);
    if (!win) return false;
    const { width, height } = screen.getPrimaryDisplay().workAreaSize;
    win.setBounds({ x: 0, y: 0, width, height }, true);
    return true;
  });

  // Export HTML content to PDF using a hidden BrowserWindow
  ipcMain.handle('export-pdf', async (event, html, defaultFilename) => {
    if (!isTrustedRendererEvent(event) || typeof html !== 'string' || html.length > 2_000_000) {
      return { success: false, error: 'Invalid PDF export request' };
    }
    const safeFilename = path.basename(defaultFilename || 'architecture.pdf').replace(/[^a-zA-Z0-9._-]/g, '-');

    // Ask user where to save
    const { canceled, filePath } = await dialog.showSaveDialog(getMainWindow(), {
      title: 'Export Architecture as PDF',
      defaultPath: safeFilename.endsWith('.pdf') ? safeFilename : `${safeFilename}.pdf`,
      filters: [{ name: 'PDF', extensions: ['pdf'] }]
    });

    if (canceled || !filePath) return { success: false };

    // Same hardened posture as render-pdf / render-image: per-job session
    // partition, sandbox, no node, no devtools, navigation and window.open
    // blocked, HTML loaded from a private temp file rather than a data: URL.
    // The previous bare `new BrowserWindow({ webPreferences: { offscreen: true } })`
    // ran the document in the default session with DevTools and window.open
    // available.
    const tmpDir = fsModule.mkdtempSync(path.join(osModule.tmpdir(), 'ncfb-pdf-'));
    const tmpFile = path.join(tmpDir, 'architecture.html');
    fsModule.writeFileSync(tmpFile, html, 'utf8');
    const pdfWin = new BrowserWindow(captureWindowOptions(`pdf:${cryptoModule.randomBytes(8).toString('hex')}`, 800, 600));
    security.denyAllSessionPermissions(pdfWin.webContents.session);
    pdfWin.webContents.on('will-navigate', (e) => e.preventDefault());
    pdfWin.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));

    try {
      await pdfWin.loadFile(tmpFile);
      // Small delay to let fonts and SVGs render
      await delay(500);
      const pdfData = await pdfWin.webContents.printToPDF({
        printBackground: true,
        pageSize: 'A4',
        margins: { top: 0.5, bottom: 0.5, left: 0.5, right: 0.5 }
      });
      fsModule.writeFileSync(filePath, pdfData);
      shell.showItemInFolder(filePath);
      return { success: true, path: filePath };
    } catch (err) {
      logger.error('PDF export failed:', err);
      return { success: false, error: err.message };
    } finally {
      pdfWin.destroy();
      fsModule.rmSync(tmpDir, { recursive: true, force: true });
    }
  });

  // --------------------------------------------------------------------------
  // Bulk page capture (hidden, sandboxed window visits every route)
  // --------------------------------------------------------------------------

  let captureCancelled = false;

  ipcMain.handle('capture-routes', async (event, req) => {
    if (!isTrustedRendererEvent(event) || !isValidCaptureRequest(req)) {
      return { success: false, error: 'Invalid capture request' };
    }
    captureCancelled = false;
    try {
      return await runCapture(
        { BrowserWindow, session, crypto: cryptoModule },
        req,
        (progress) => { try { event.sender.send('capture-progress', progress); } catch { /* window gone */ } },
        () => captureCancelled,
      );
    } catch (err) {
      logger.error('Bulk capture failed:', err);
      return { success: false, error: err.message };
    }
  });

  ipcMain.on('cancel-capture', (event) => {
    if (isTrustedRendererEvent(event)) captureCancelled = true;
  });

  // Render an HTML document to PDF bytes (base64) without a save dialog. Used by
  // the deck export, which stores the result under the project's exports/ via Flask.
  ipcMain.handle('render-pdf', async (event, html, options) => {
    if (!isTrustedRendererEvent(event) || typeof html !== 'string' || html.length > 80_000_000) {
      return { success: false, error: 'Invalid PDF render request' };
    }
    const landscape = Boolean(options && options.landscape);
    const tmpDir = fsModule.mkdtempSync(path.join(osModule.tmpdir(), 'ncfb-pdf-'));
    const tmpFile = path.join(tmpDir, 'deck.html');
    fsModule.writeFileSync(tmpFile, html, 'utf8');
    const pdfWin = new BrowserWindow(captureWindowOptions(`pdf:${cryptoModule.randomBytes(8).toString('hex')}`, 1280, 720));
    security.denyAllSessionPermissions(pdfWin.webContents.session);
    pdfWin.webContents.on('will-navigate', (e) => e.preventDefault());
    pdfWin.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
    try {
      await pdfWin.loadFile(tmpFile);
      await delay(500);
      const pdfData = await pdfWin.webContents.printToPDF({
        printBackground: true,
        landscape,
        pageSize: { width: 13.333, height: 7.5 },
        margins: { top: 0, bottom: 0, left: 0, right: 0 },
        preferCSSPageSize: true,
      });
      return { success: true, data: pdfData.toString('base64') };
    } catch (err) {
      logger.error('PDF render failed:', err);
      return { success: false, error: err.message };
    } finally {
      pdfWin.destroy();
      fsModule.rmSync(tmpDir, { recursive: true, force: true });
    }
  });

  // Render a self-contained HTML document (e.g. the flow map SVG) to a PNG.
  ipcMain.handle('render-image', async (event, html, options) => {
    const width = options && Number.isInteger(options.width) ? options.width : 0;
    const height = options && Number.isInteger(options.height) ? options.height : 0;
    if (!isTrustedRendererEvent(event) || typeof html !== 'string' || html.length > 80_000_000
        || width < 100 || width > 8000 || height < 100 || height > 8000) {
      return { success: false, error: 'Invalid image render request' };
    }
    const tmpDir = fsModule.mkdtempSync(path.join(osModule.tmpdir(), 'ncfb-img-'));
    const tmpFile = path.join(tmpDir, 'image.html');
    fsModule.writeFileSync(tmpFile, html, 'utf8');
    const win = new BrowserWindow(captureWindowOptions(`img:${cryptoModule.randomBytes(8).toString('hex')}`, width, height));
    security.denyAllSessionPermissions(win.webContents.session);
    win.webContents.on('will-navigate', (e) => e.preventDefault());
    win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
    try {
      await win.loadFile(tmpFile);
      await delay(300);
      const image = await win.webContents.capturePage({ x: 0, y: 0, width, height });
      return { success: true, data: image.toPNG().toString('base64') };
    } catch (err) {
      logger.error('Image render failed:', err);
      return { success: false, error: err.message };
    } finally {
      win.destroy();
      fsModule.rmSync(tmpDir, { recursive: true, force: true });
    }
  });
}

module.exports = { registerIpcHandlers, IMPORT_TRUST_MESSAGE };
