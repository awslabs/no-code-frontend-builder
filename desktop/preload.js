// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

const { contextBridge, ipcRenderer } = require('electron');

// Generated previews render in child frames and must not receive desktop IPC.
if (process.isMainFrame) {
contextBridge.exposeInMainWorld('noCodeFrontendBuilder', {
  platform: process.platform,
  isElectron: true,
  isWindows: process.platform === 'win32',
  isMac: process.platform === 'darwin',
  isLinux: process.platform === 'linux',
  
  // Open folder selection dialog
  selectFolder: () => ipcRenderer.invoke('select-folder'),
  
  // Open file in system file manager
  showInFolder: (path) => ipcRenderer.invoke('show-in-folder', path),
  
  // Capture screenshot of the preview iframe area
  captureScreenshot: (iframeRect) => ipcRenderer.invoke('capture-screenshot', iframeRect),
  
  // Show native OS notification
  showNotification: (title, body) => ipcRenderer.invoke('show-notification', { title, body }),

  // Get current window size
  getWindowSize: () => ipcRenderer.invoke('get-window-size'),

  // Resize window to fill screen
  resizeWindow: () => ipcRenderer.invoke('resize-window'),

  // Export HTML content to PDF via Electron's printToPDF
  exportPDF: (html, defaultFilename) => ipcRenderer.invoke('export-pdf', html, defaultFilename),

  // Visit every route of the running preview in a hidden sandboxed window and
  // return {route, png(base64), error, errors[]} per route.
  captureRoutes: (request) => ipcRenderer.invoke('capture-routes', request),
  onCaptureProgress: (callback) => {
    const listener = (_event, progress) => callback(progress);
    ipcRenderer.on('capture-progress', listener);
    return () => ipcRenderer.removeListener('capture-progress', listener);
  },
  cancelCapture: () => ipcRenderer.send('cancel-capture'),

  // Presentation keys (Escape / ArrowLeft / ArrowRight) relayed by the main
  // process while HTML fullscreen is active, so they work even when the
  // preview iframe holds keyboard focus.
  onPresentationKey: (callback) => {
    const listener = (_event, key) => { if (typeof key === 'string') callback(key); };
    ipcRenderer.on('presentation-key', listener);
    return () => ipcRenderer.removeListener('presentation-key', listener);
  },

  // Render HTML to PDF bytes (base64) without a save dialog
  renderPDF: (html, options) => ipcRenderer.invoke('render-pdf', html, options),

  // Render self-contained HTML to a PNG (base64) — used for the flow map export
  renderImage: (html, options) => ipcRenderer.invoke('render-image', html, options),
});
}
