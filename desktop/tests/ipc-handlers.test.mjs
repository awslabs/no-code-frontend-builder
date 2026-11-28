// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import path from 'node:path';

const require = createRequire(import.meta.url);
const { registerIpcHandlers, IMPORT_TRUST_MESSAGE } = require('../ipc-handlers.js');

// ---------------------------------------------------------------------------
// Fakes
// ---------------------------------------------------------------------------

function fakeIpcMain() {
  const handles = new Map();
  const ons = new Map();
  return {
    handle: (channel, fn) => handles.set(channel, fn),
    on: (channel, fn) => ons.set(channel, fn),
    handles,
    ons,
    invoke: (channel, ...args) => handles.get(channel)(...args),
    emit: (channel, ...args) => ons.get(channel)(...args),
  };
}

// Hidden render/screenshot window double covering both `new BrowserWindow()`
// and BrowserWindow.fromWebContents lookups.
function fakeBrowserWindowClass() {
  const instances = [];
  class FakeBrowserWindow {
    constructor(options) {
      this.options = options;
      this.destroyed = false;
      this.loaded = [];
      const wc = {
        listeners: {},
        on: (event, fn) => { wc.listeners[event] = fn; },
        setWindowOpenHandler: (fn) => { wc.windowOpenHandler = fn; },
        printToPDF: async (opts) => { this.pdfOptions = opts; return Buffer.from('PDFDATA'); },
        capturePage: async (rect) => { this.captureRect = rect; return { toPNG: () => Buffer.from('PNGDATA') }; },
        session: {
          handlers: {},
          setPermissionRequestHandler(fn) { this.handlers.request = fn; },
          setPermissionCheckHandler(fn) { this.handlers.check = fn; },
          setDisplayMediaRequestHandler(fn) { this.handlers.displayMedia = fn; },
        },
      };
      this.webContents = wc;
      instances.push(this);
    }
    async loadFile(file) { this.loaded.push({ kind: 'file', target: file }); }
    async loadURL(url) { this.loaded.push({ kind: 'url', target: url }); }
    destroy() { this.destroyed = true; }
    static fromWebContents(sender) { return FakeBrowserWindow.senderWindow?.(sender) ?? null; }
  }
  FakeBrowserWindow.instances = instances;
  return FakeBrowserWindow;
}

function fakeFs() {
  const writes = [];
  const removed = [];
  return {
    writes,
    removed,
    mkdtempSync: (prefix) => `${prefix}rand`,
    writeFileSync: (file, data) => writes.push({ file, data }),
    rmSync: (dir, opts) => removed.push({ dir, opts }),
  };
}

function fakeNotificationClass(supported = true) {
  const instances = [];
  class FakeNotification {
    constructor(opts) {
      this.opts = opts;
      this.listeners = {};
      this.shown = false;
      instances.push(this);
    }
    on(event, fn) { this.listeners[event] = fn; }
    show() { this.shown = true; }
    static isSupported() { return supported; }
  }
  FakeNotification.instances = instances;
  return FakeNotification;
}

function setup(overrides = {}) {
  const ipc = fakeIpcMain();
  const frame = {};
  const BrowserWindow = fakeBrowserWindowClass();
  const Notification = fakeNotificationClass();
  const fsModule = fakeFs();
  const shellCalls = [];
  const mainWindow = {
    focused: 0,
    minimized: false,
    isMinimized() { return this.minimized; },
    restore() { this.minimized = false; },
    focus() { this.focused += 1; },
  };
  const deps = {
    ipcMain: ipc,
    dialog: {},
    shell: { showItemInFolder: (p) => shellCalls.push(p) },
    Notification,
    BrowserWindow,
    screen: { getPrimaryDisplay: () => ({ workAreaSize: { width: 1920, height: 1080 } }) },
    session: { marker: 'session' },
    getMainWindow: () => mainWindow,
    getMainFrame: () => frame,
    getProjectsDir: () => path.join(path.sep, 'proj'),
    fsModule,
    osModule: { tmpdir: () => path.join(path.sep, 'tmpdir') },
    platform: 'linux',
    delay: async () => {},
    ...overrides,
  };
  registerIpcHandlers(deps);
  return {
    ipc,
    deps,
    mainWindow,
    BrowserWindow,
    Notification,
    fsModule,
    shellCalls,
    // Sender-frame identity with the main frame is what security-utils
    // (the real module — nothing is stubbed there) treats as trusted.
    trusted: (sender = {}) => ({ senderFrame: frame, sender }),
    untrusted: (sender = {}) => ({ senderFrame: {}, sender }),
  };
}

// ---------------------------------------------------------------------------
// Channel registration
// ---------------------------------------------------------------------------

describe('IPC channel registration', () => {
  it('registers exactly the channels preload.js invokes, under their exact names', () => {
    const { ipc } = setup();
    // A drifted channel name silently breaks the renderer: assert the sets.
    assert.deepEqual([...ipc.handles.keys()].sort(), [
      'capture-routes',
      'capture-screenshot',
      'export-pdf',
      'get-window-size',
      'render-image',
      'render-pdf',
      'resize-window',
      'select-folder',
      'show-in-folder',
      'show-notification',
    ]);
    assert.deepEqual([...ipc.ons.keys()], ['cancel-capture']);
  });
});

// ---------------------------------------------------------------------------
// Dialog / shell / notification handlers
// ---------------------------------------------------------------------------

describe('select-folder', () => {
  it('returns the chosen directory from the open dialog', async () => {
    const opened = [];
    const { ipc, trusted, mainWindow } = setup({
      dialog: { showOpenDialog: async (win, opts) => { opened.push({ win, opts }); return { canceled: false, filePaths: ['/picked'] }; } },
    });
    assert.equal(await ipc.invoke('select-folder', trusted()), '/picked');
    assert.equal(opened[0].win, mainWindow, 'dialog must be parented to the main window');
    assert.deepEqual(opened[0].opts, {
      properties: ['openDirectory'],
      title: 'Select Project Folder',
      buttonLabel: 'Import Project',
      message: IMPORT_TRUST_MESSAGE,
    });
  });

  it('says to import only trusted projects before analysis starts', async () => {
    const opened = [];
    const { ipc, trusted } = setup({
      dialog: { showOpenDialog: async (win, opts) => { opened.push(opts); return { canceled: true, filePaths: [] }; } },
    });
    await ipc.invoke('select-folder', trusted());
    const { message } = opened[0];
    assert.match(message, /^Import only projects you trust\./);
    assert.match(message, /Analysis sends project content to Kiro/);
    assert.match(message, /installs, previews and Kiro's commands run with your Mac account's access/);
    assert.doesNotMatch(message, /sandbox/i, 'nothing here is a sandbox');
  });

  it('returns null when cancelled and for untrusted senders (no dialog shown)', async () => {
    let shown = 0;
    const { ipc, trusted, untrusted } = setup({
      dialog: { showOpenDialog: async () => { shown += 1; return { canceled: true, filePaths: [] }; } },
    });
    assert.equal(await ipc.invoke('select-folder', trusted()), null);
    assert.equal(await ipc.invoke('select-folder', untrusted()), null);
    assert.equal(shown, 1, 'untrusted sender must not open a dialog');
  });
});

describe('show-in-folder', () => {
  it('reveals paths inside the projects directory only', async () => {
    const { ipc, trusted, shellCalls } = setup();
    const inside = path.join(path.sep, 'proj', 'p1', 'index.html');
    assert.equal(await ipc.invoke('show-in-folder', trusted(), inside), true);
    assert.deepEqual(shellCalls, [path.resolve(inside)]);
  });

  it('rejects escapes, non-strings, and untrusted senders without touching the shell', async () => {
    const { ipc, trusted, untrusted, shellCalls } = setup();
    assert.equal(await ipc.invoke('show-in-folder', trusted(), path.join(path.sep, 'proj', '..', 'etc', 'passwd')), false);
    assert.equal(await ipc.invoke('show-in-folder', trusted(), 42), false);
    assert.equal(await ipc.invoke('show-in-folder', untrusted(), path.join(path.sep, 'proj', 'p1')), false);
    assert.deepEqual(shellCalls, []);
  });
});

describe('show-notification', () => {
  it('shows a bounded notification and focuses the window on click', async () => {
    const { ipc, trusted, Notification, mainWindow } = setup();
    const ok = await ipc.invoke('show-notification', trusted(), { title: 'T'.repeat(300), body: 'B' });
    assert.equal(ok, true);
    const n = Notification.instances[0];
    assert.equal(n.opts.title.length, 200, 'title must be clipped to 200 chars');
    assert.equal(n.opts.body, 'B');
    assert.equal(n.opts.silent, false);
    assert.equal(n.shown, true);
    mainWindow.minimized = true;
    n.listeners.click();
    assert.equal(mainWindow.minimized, false, 'click must restore a minimized window');
    assert.equal(mainWindow.focused, 1);
  });

  it('returns false when unsupported, for bad payloads, and for untrusted senders', async () => {
    const unsupported = setup({ Notification: fakeNotificationClass(false) });
    assert.equal(await unsupported.ipc.invoke('show-notification', unsupported.trusted(), { title: 't', body: 'b' }), false);

    const { ipc, trusted, untrusted, Notification } = setup();
    assert.equal(await ipc.invoke('show-notification', trusted(), { title: 7, body: 'b' }), false);
    assert.equal(await ipc.invoke('show-notification', untrusted(), { title: 't', body: 'b' }), false);
    assert.equal(Notification.instances.length, 0);
  });
});

// ---------------------------------------------------------------------------
// Screenshot and window geometry
// ---------------------------------------------------------------------------

function screenshotSetup(platform, zoom = 1) {
  const cropCalls = [];
  const fullImage = {
    toDataURL: () => 'data:full',
    crop: (rect) => { cropCalls.push(rect); return { toDataURL: () => 'data:cropped' }; },
  };
  const senderWindow = {
    getContentSize: () => [1000, 800],
    getSize: () => [1200, 900],
    bounds: [],
    setBounds(b, animate) { this.bounds.push({ b, animate }); },
    webContents: { capturePage: async () => fullImage, getZoomFactor: () => zoom },
  };
  const env = setup({ platform });
  env.BrowserWindow.senderWindow = () => senderWindow;
  return { ...env, cropCalls, senderWindow };
}

describe('capture-screenshot', () => {
  it('returns the full page when no rect is supplied', async () => {
    const { ipc, trusted } = screenshotSetup('linux');
    assert.equal(await ipc.invoke('capture-screenshot', trusted(), undefined), 'data:full');
  });

  it('crops with the zoom factor (and the fixed 2x factor on macOS)', async () => {
    const rect = { x: 10, y: 20, width: 100, height: 50 };
    const linux = screenshotSetup('linux');
    await linux.ipc.invoke('capture-screenshot', linux.trusted(), rect);
    assert.deepEqual(linux.cropCalls, [{ x: 10, y: 20, width: 100, height: 50 }]);

    const mac = screenshotSetup('darwin');
    assert.equal(await mac.ipc.invoke('capture-screenshot', mac.trusted(), rect), 'data:cropped');
    assert.deepEqual(mac.cropCalls, [{ x: 20, y: 40, width: 200, height: 100 }]);
  });

  it('returns null for invalid rects (real isValidCaptureRect) and untrusted senders', async () => {
    const env = screenshotSetup('linux');
    // Extends past the 1000x800 content size.
    assert.equal(await env.ipc.invoke('capture-screenshot', env.trusted(), { x: 900, y: 0, width: 200, height: 100 }), null);
    assert.equal(await env.ipc.invoke('capture-screenshot', env.trusted(), { x: -1, y: 0, width: 10, height: 10 }), null);
    assert.equal(await env.ipc.invoke('capture-screenshot', env.untrusted(), undefined), null);
    assert.deepEqual(env.cropCalls, []);
  });
});

describe('get-window-size / resize-window', () => {
  it('reports window and work-area size', async () => {
    const { ipc, trusted } = screenshotSetup('linux');
    assert.deepEqual(await ipc.invoke('get-window-size', trusted()), {
      width: 1200, height: 900, screenWidth: 1920, screenHeight: 1080,
    });
  });

  it('resizes to the work area and rejects untrusted senders', async () => {
    const env = screenshotSetup('linux');
    assert.equal(await env.ipc.invoke('resize-window', env.trusted()), true);
    assert.deepEqual(env.senderWindow.bounds, [{ b: { x: 0, y: 0, width: 1920, height: 1080 }, animate: true }]);
    assert.equal(await env.ipc.invoke('resize-window', env.untrusted()), false);
    assert.equal(await env.ipc.invoke('get-window-size', env.untrusted()), null);
  });
});

// ---------------------------------------------------------------------------
// export-pdf
// ---------------------------------------------------------------------------

describe('export-pdf', () => {
  it('sanitizes the suggested filename, renders, writes and reveals the PDF', async () => {
    const saves = [];
    const env = setup({
      dialog: { showSaveDialog: async (win, opts) => { saves.push({ win, opts }); return { canceled: false, filePath: '/out/deck.pdf' }; } },
    });
    const result = await env.ipc.invoke('export-pdf', env.trusted(), '<h1>hi</h1>', '../../evil name!.pdf');
    assert.deepEqual(result, { success: true, path: '/out/deck.pdf' });
    assert.equal(saves[0].opts.defaultPath, 'evil-name-.pdf', 'basename only, unsafe chars replaced');
    const win = env.BrowserWindow.instances[0];
    // Hardened posture from the real captureWindowOptions:
    // previously a bare default-session window with DevTools and window.open.
    assert.equal(win.options.show, false);
    assert.equal(win.options.width, 800);
    assert.equal(win.options.height, 600);
    assert.match(win.options.webPreferences.partition, /^pdf:[0-9a-f]{16}$/);
    assert.equal(win.options.webPreferences.sandbox, true);
    assert.equal(win.options.webPreferences.contextIsolation, true);
    assert.equal(win.options.webPreferences.nodeIntegration, false);
    assert.equal(win.options.webPreferences.devTools, false);
    let prevented = 0;
    win.webContents.listeners['will-navigate']({ preventDefault: () => { prevented += 1; } });
    assert.equal(prevented, 1);
    assert.deepEqual(win.webContents.windowOpenHandler(), { action: 'deny' });
    // The HTML goes through a private temp file (not a data: URL) that is removed afterwards.
    const tmpDir = `${path.join(path.sep, 'tmpdir', 'ncfb-pdf-')}rand`;
    assert.equal(win.loaded[0].kind, 'file');
    assert.equal(win.loaded[0].target, path.join(tmpDir, 'architecture.html'));
    assert.equal(win.pdfOptions.pageSize, 'A4');
    assert.deepEqual(env.fsModule.writes, [
      { file: path.join(tmpDir, 'architecture.html'), data: '<h1>hi</h1>' },
      { file: '/out/deck.pdf', data: Buffer.from('PDFDATA') },
    ]);
    assert.equal(env.fsModule.removed[0].dir, tmpDir);
    assert.deepEqual(env.shellCalls, ['/out/deck.pdf']);
    assert.equal(win.destroyed, true);
  });

  it('cancelled dialog, oversized html and untrusted senders create no window', async () => {
    const env = setup({ dialog: { showSaveDialog: async () => ({ canceled: true }) } });
    assert.deepEqual(await env.ipc.invoke('export-pdf', env.trusted(), 'x', 'a.pdf'), { success: false });
    assert.deepEqual(await env.ipc.invoke('export-pdf', env.trusted(), 'x'.repeat(2_000_001), 'a.pdf'),
      { success: false, error: 'Invalid PDF export request' });
    assert.deepEqual(await env.ipc.invoke('export-pdf', env.untrusted(), 'x', 'a.pdf'),
      { success: false, error: 'Invalid PDF export request' });
    assert.equal(env.BrowserWindow.instances.length, 0);
  });
});

// ---------------------------------------------------------------------------
// capture-routes / cancel-capture
// ---------------------------------------------------------------------------

const validCaptureReq = () => ({
  devUrl: 'http://localhost:5173',
  routes: ['/', '/about'],
  width: 1280,
  height: 720,
  theme: 'dark',
});

describe('capture-routes', () => {
  it('runs the capture with the injected electron modules and forwards progress', async () => {
    const captured = {};
    const sent = [];
    const env = setup({
      runCapture: async (modules, req, onProgress, isCancelled) => {
        Object.assign(captured, { modules, req, isCancelled });
        onProgress({ index: 0, total: 2, route: '/' });
        return { success: true, cancelled: false, results: [] };
      },
    });
    const event = env.trusted({ send: (channel, payload) => sent.push({ channel, payload }) });
    const result = await env.ipc.invoke('capture-routes', event, validCaptureReq());
    assert.deepEqual(result, { success: true, cancelled: false, results: [] });
    assert.equal(captured.modules.BrowserWindow, env.BrowserWindow);
    assert.equal(captured.modules.session, env.deps.session);
    assert.ok(captured.modules.crypto, 'crypto module must be passed through for partitions');
    assert.deepEqual(captured.req, validCaptureReq());
    assert.deepEqual(sent, [{ channel: 'capture-progress', payload: { index: 0, total: 2, route: '/' } }]);
  });

  it('rejects requests that fail the real isValidCaptureRequest without running a capture', async () => {
    let ran = 0;
    const env = setup({ runCapture: async () => { ran += 1; return { success: true }; } });
    const bad = [
      { ...validCaptureReq(), devUrl: 'http://evil.example.com' },         // non-loopback
      { ...validCaptureReq(), routes: [] },                                 // empty route list
      { ...validCaptureReq(), routes: ['relative'] },                       // not an absolute path
      { ...validCaptureReq(), width: 10 },                                  // viewport too small
      { ...validCaptureReq(), theme: 'sepia' },                             // unknown theme
    ];
    for (const req of bad) {
      assert.deepEqual(await env.ipc.invoke('capture-routes', env.trusted({ send: () => {} }), req),
        { success: false, error: 'Invalid capture request' });
    }
    assert.deepEqual(await env.ipc.invoke('capture-routes', env.untrusted({ send: () => {} }), validCaptureReq()),
      { success: false, error: 'Invalid capture request' });
    assert.equal(ran, 0);
  });

  it('cancel-capture flips the cancellation flag for trusted senders only, and a new capture resets it', async () => {
    let isCancelled;
    const env = setup({
      runCapture: async (_m, _r, _p, cancelled) => { isCancelled = cancelled; return { success: true }; },
    });
    const event = env.trusted({ send: () => {} });
    await env.ipc.invoke('capture-routes', event, validCaptureReq());
    assert.equal(isCancelled(), false);

    env.ipc.emit('cancel-capture', env.untrusted());
    assert.equal(isCancelled(), false, 'untrusted cancel must be ignored');

    env.ipc.emit('cancel-capture', env.trusted());
    assert.equal(isCancelled(), true);

    await env.ipc.invoke('capture-routes', event, validCaptureReq());
    assert.equal(isCancelled(), false, 'starting a capture resets the flag');
  });

  it('a throwing capture is reported as a failure result', async () => {
    const env = setup({ runCapture: async () => { throw new Error('boom'); } });
    assert.deepEqual(await env.ipc.invoke('capture-routes', env.trusted({ send: () => {} }), validCaptureReq()),
      { success: false, error: 'boom' });
  });
});

// ---------------------------------------------------------------------------
// render-pdf / render-image
// ---------------------------------------------------------------------------

describe('render-pdf', () => {
  it('renders in a hardened hidden window, returns base64, and cleans up', async () => {
    const env = setup();
    const result = await env.ipc.invoke('render-pdf', env.trusted(), '<html/>', { landscape: true });
    assert.deepEqual(result, { success: true, data: Buffer.from('PDFDATA').toString('base64') });

    const win = env.BrowserWindow.instances[0];
    // Hardened posture from the real captureWindowOptions.
    assert.equal(win.options.show, false);
    assert.equal(win.options.width, 1280);
    assert.equal(win.options.height, 720);
    assert.match(win.options.webPreferences.partition, /^pdf:[0-9a-f]{16}$/);
    assert.equal(win.options.webPreferences.sandbox, true);
    assert.equal(win.options.webPreferences.nodeIntegration, false);
    // Navigation and window.open are blocked.
    let prevented = 0;
    win.webContents.listeners['will-navigate']({ preventDefault: () => { prevented += 1; } });
    assert.equal(prevented, 1);
    assert.deepEqual(win.webContents.windowOpenHandler(), { action: 'deny' });
    // The HTML went through a temp file that is removed afterwards.
    const tmpDir = `${path.join(path.sep, 'tmpdir', 'ncfb-pdf-')}rand`;
    assert.deepEqual(env.fsModule.writes, [{ file: path.join(tmpDir, 'deck.html'), data: '<html/>' }]);
    assert.equal(env.fsModule.removed[0].dir, tmpDir);
    assert.deepEqual(env.fsModule.removed[0].opts, { recursive: true, force: true });
    assert.equal(win.pdfOptions.landscape, true);
    assert.equal(win.pdfOptions.preferCSSPageSize, true);
    assert.equal(win.destroyed, true);
  });

  it('rejects non-string html and untrusted senders before touching the filesystem', async () => {
    const env = setup();
    assert.deepEqual(await env.ipc.invoke('render-pdf', env.trusted(), 42, {}),
      { success: false, error: 'Invalid PDF render request' });
    assert.deepEqual(await env.ipc.invoke('render-pdf', env.untrusted(), '<html/>', {}),
      { success: false, error: 'Invalid PDF render request' });
    assert.deepEqual(env.fsModule.writes, []);
    assert.equal(env.BrowserWindow.instances.length, 0);
  });
});

describe('render-image', () => {
  it('captures the requested area as PNG in a hardened hidden window', async () => {
    const env = setup();
    const result = await env.ipc.invoke('render-image', env.trusted(), '<svg/>', { width: 800, height: 600 });
    assert.deepEqual(result, { success: true, data: Buffer.from('PNGDATA').toString('base64') });
    const win = env.BrowserWindow.instances[0];
    assert.match(win.options.webPreferences.partition, /^img:[0-9a-f]{16}$/);
    assert.equal(win.options.width, 800);
    assert.equal(win.options.height, 600);
    assert.deepEqual(win.captureRect, { x: 0, y: 0, width: 800, height: 600 });
    assert.equal(win.destroyed, true);
    assert.equal(env.fsModule.removed.length, 1);
  });

  it('rejects out-of-range dimensions, non-integer dimensions and untrusted senders', async () => {
    const env = setup();
    const error = { success: false, error: 'Invalid image render request' };
    assert.deepEqual(await env.ipc.invoke('render-image', env.trusted(), '<svg/>', { width: 99, height: 600 }), error);
    assert.deepEqual(await env.ipc.invoke('render-image', env.trusted(), '<svg/>', { width: 800, height: 8001 }), error);
    assert.deepEqual(await env.ipc.invoke('render-image', env.trusted(), '<svg/>', { width: 1.5, height: 600 }), error);
    assert.deepEqual(await env.ipc.invoke('render-image', env.untrusted(), '<svg/>', { width: 800, height: 600 }), error);
    assert.equal(env.BrowserWindow.instances.length, 0);
    assert.deepEqual(env.fsModule.writes, []);
  });
});

// ---------------------------------------------------------------------------
// Logging: injected logger and level mapping
// ---------------------------------------------------------------------------

function recordingLogger() {
  const lines = [];
  const at = (level) => (...args) => lines.push({ level, text: args.map(String).join(' ') });
  return { lines, debug: at('debug'), info: at('info'), warn: at('warn'), error: at('error') };
}

describe('logging', () => {
  it('reports an unsupported notification backend at warn', async () => {
    const logger = recordingLogger();
    const env = setup({ Notification: fakeNotificationClass(false), logger });
    assert.equal(await env.ipc.invoke('show-notification', env.trusted(), { title: 't', body: 'b' }), false);
    assert.deepEqual(logger.lines, [{ level: 'warn', text: 'Notifications not supported on this system' }]);
  });

  it('reports a failed screenshot at error with the original error', async () => {
    const logger = recordingLogger();
    const env = setup({ platform: 'linux', logger });
    env.BrowserWindow.senderWindow = () => ({
      getContentSize: () => [1000, 800],
      webContents: { capturePage: async () => { throw new Error('gpu lost'); }, getZoomFactor: () => 1 },
    });
    assert.equal(await env.ipc.invoke('capture-screenshot', env.trusted(), undefined), null);
    assert.equal(logger.lines.length, 1);
    assert.equal(logger.lines[0].level, 'error');
    assert.match(logger.lines[0].text, /^Screenshot capture failed: Error: gpu lost/);
  });

  it('reports failed renders at error and still returns the error to the renderer', async () => {
    const logger = recordingLogger();
    const env = setup({ logger });
    env.BrowserWindow.prototype.loadFile = async () => { throw new Error('load boom'); };
    const pdf = await env.ipc.invoke('render-pdf', env.trusted(), '<p/>', {});
    const img = await env.ipc.invoke('render-image', env.trusted(), '<svg/>', { width: 800, height: 600 });
    assert.deepEqual(pdf, { success: false, error: 'load boom' });
    assert.deepEqual(img, { success: false, error: 'load boom' });
    assert.deepEqual(logger.lines.map((l) => [l.level, l.text.split(':')[0]]), [
      ['error', 'PDF render failed'],
      ['error', 'Image render failed'],
    ]);
  });

  it('never logs during a successful, trusted call', async () => {
    const logger = recordingLogger();
    const env = setup({ logger });
    assert.equal(await env.ipc.invoke('show-notification', env.trusted(), { title: 't', body: 'b' }), true);
    assert.deepEqual(logger.lines, []);
  });
});

// ---------------------------------------------------------------------------
// per-job render sessions deny every permission
// ---------------------------------------------------------------------------

describe('render window sessions', () => {
  const cases = [
    ['export-pdf', ['<h1>x</h1>', 'a.pdf'], { dialog: { showSaveDialog: async () => ({ canceled: false, filePath: '/out/a.pdf' }) } }],
    ['render-pdf', ['<html/>', {}], {}],
    ['render-image', ['<svg/>', { width: 800, height: 600 }], {}],
  ];
  for (const [channel, args, overrides] of cases) {
    it(`${channel} installs deny-all permission handlers on its partition`, async () => {
      const env = setup(overrides);
      await env.ipc.invoke(channel, env.trusted(), ...args);
      const { handlers } = env.BrowserWindow.instances[0].webContents.session;
      let granted;
      handlers.request(null, 'media', (ok) => { granted = ok; });
      assert.equal(granted, false);
      assert.equal(handlers.check(null, 'geolocation'), false);
      let media;
      handlers.displayMedia({}, (r) => { media = r; });
      assert.deepEqual(media, {});
    });
  }
});
