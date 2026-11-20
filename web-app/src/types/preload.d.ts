// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// Declare the Electron API exposed via preload (desktop/preload.js). Keep in
// sync with desktop/preload.js: every member preload defines is listed here,
// and none is optional, because preload defines the whole bridge in one
// exposeInMainWorld call (the bridge itself is absent outside Electron, hence
// the `?` on noCodeFrontendBuilder). Return shapes follow the matching
// ipcMain.handle implementations in desktop/ipc-handlers.js.
declare global {
  interface Window {
    noCodeFrontendBuilder?: {
      platform: string
      isElectron: boolean
      isWindows: boolean
      isMac: boolean
      isLinux: boolean
      selectFolder: () => Promise<string | null>
      showInFolder: (path: string) => Promise<boolean>
      captureScreenshot: (rect: {x: number, y: number, width: number, height: number}) => Promise<string | null>
      showNotification: (title: string, body: string) => Promise<boolean>
      getWindowSize: () => Promise<{width: number, height: number, screenWidth: number, screenHeight: number} | null>
      resizeWindow: () => Promise<boolean>
      exportPDF: (html: string, defaultFilename?: string) => Promise<{ success: boolean; path?: string; error?: string }>
      captureRoutes: (request: { devUrl: string; routes: string[]; width: number; height: number; theme?: 'light' | 'dark' | null }) => Promise<{ success: boolean; error?: string; cancelled?: boolean; results: { route: string; png: string | null; error: string | null; errors: { kind: string; message: string; source: string; line: number | null }[] }[] }>
      onCaptureProgress: (cb: (p: { index: number; total: number; route: string }) => void) => () => void
      cancelCapture: () => void
      onPresentationKey: (cb: (key: string) => void) => () => void
      renderPDF: (html: string, options?: { landscape?: boolean }) => Promise<{ success: boolean; data?: string; error?: string }>
      renderImage: (html: string, options: { width: number; height: number }) => Promise<{ success: boolean; data?: string; error?: string }>
    }
  }
}

export {}
