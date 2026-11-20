// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

const { app, BrowserWindow, dialog, shell, screen, session, ipcMain, Notification, Menu, nativeTheme } = require('electron');
const { spawn, execSync, spawnSync } = require('child_process');
const path = require('path');
const fs = require('fs');
const { pathToFileURL } = require('url');
const { getNodePath, getNpmPath, getPythonPath } = require('./runtime-paths');
const { createBackendProcess } = require('./backend-process');
const { registerIpcHandlers } = require('./ipc-handlers');
const { readBuilderThemePreference, resolveBuilderTheme, backgroundColorFor } = require('./builder-theme');
const { createLogger } = require('./logger');
const { claimSingleInstance } = require('./single-instance');
const { findKiroCliViaLoginShell } = require('./kiro-cli-path');
const {
  isAllowedPermission,
  isLoopbackUrl,
  shouldAttachBackendAuth,
  powershellEncodedCommandArgs,
} = require('./security-utils');

let mainWindow;
let mainWindowCreated = false;

// Levelled, prefixed logging for the main process (see logger.js). debug
// lines are shown only with --verbose or NO_CODE_FRONTEND_BUILDER_VERBOSE=1;
// backend-process.js and ipc-handlers.js create their own 'backend' and
// 'ipc' loggers by default.
const log = createLogger('main');

// Flask lifecycle (spawn, health probe, shutdown, orphan and dev-server
// cleanup) lives in backend-process.js; main.js supplies the Electron-side
// path lookups and the kiro-cli resolver. The per-launch API token generated
// there is the one setupBackendRequestAuth attaches to renderer requests.
const backend = createBackendProcess({
  backendDir: () => getAppPath('backend'),
  baseDir: () => (app.isPackaged ? path.join(process.resourcesPath, 'app') : __dirname),
  projectsDir: () => getProjectsDir(),
  appVersion: () => app.getVersion(),
  resolveKiroBin: () => {
    const kiroCheck = checkKiroCli();
    return kiroCheck.available && kiroCheck.path ? kiroCheck.path : '';
  },
});
const FLASK_PORT = backend.port;
const FLASK_API_TOKEN = backend.token;
const FLASK_API_TOKEN_HEADER = backend.tokenHeader;

// Platform detection
const isWindows = process.platform === 'win32';
const isMac = process.platform === 'darwin';
const isLinux = process.platform === 'linux';
const PRODUCT_NAME = 'No-Code Frontend Builder';
const PROJECTS_FOLDER = PRODUCT_NAME;

function getMainFrame() {
  return mainWindow?.webContents?.mainFrame;
}

function getProjectsDir() {
  const projectsDir = path.join(app.getPath('documents'), PROJECTS_FOLDER, 'projects');
  fs.mkdirSync(projectsDir, { recursive: true });
  return projectsDir;
}

// ============================================================================
// IPC HANDLERS
// ============================================================================

// The renderer IPC surface lives in ipc-handlers.js; main.js supplies the
// Electron modules and the window/frame/paths accessors. Registered at module
// load, exactly as the inline handlers were.
registerIpcHandlers({
  ipcMain,
  dialog,
  shell,
  Notification,
  BrowserWindow,
  screen,
  session,
  getMainWindow: () => mainWindow,
  getMainFrame,
  getProjectsDir: () => getProjectsDir(),
});

// ============================================================================
// PERMISSION HANDLERS
// ============================================================================

// Permission requests: deny everything except HTML fullscreen for the app renderer
function setupPermissionHandler() {
  const appUrl = pathToFileURL(getAppPath('web-app/index.html')).toString();
  session.defaultSession.setPermissionRequestHandler((webContents, permission, callback, details) => {
    const requestingUrl = details?.requestingUrl || webContents.getURL();
    callback(isAllowedPermission(permission, requestingUrl, appUrl));
  });

  // Also handle permission checks
  session.defaultSession.setPermissionCheckHandler((webContents, permission, requestingOrigin) => {
    return isAllowedPermission(permission, requestingOrigin || webContents.getURL(), appUrl);
  });

  session.defaultSession.setDisplayMediaRequestHandler((_request, callback) => callback({}));
}

function setupBackendRequestAuth() {
  const filter = {
    // Only the address Flask binds; see shouldAttachBackendAuth.
    urls: [`http://127.0.0.1:${FLASK_PORT}/api/*`],
  };

  session.defaultSession.webRequest.onBeforeSendHeaders(filter, (details, callback) => {
    if (shouldAttachBackendAuth(details, getMainFrame(), FLASK_PORT)) {
      details.requestHeaders[FLASK_API_TOKEN_HEADER] = FLASK_API_TOKEN;
    }
    callback({ requestHeaders: details.requestHeaders });
  });
}

// Get the correct paths depending on whether we're in dev or production
function getResourcePath(relativePath) {
  if (app.isPackaged) {
    return path.join(process.resourcesPath, relativePath);
  }
  return path.join(__dirname, relativePath);
}

function getAppPath(relativePath) {
  if (app.isPackaged) {
    return path.join(process.resourcesPath, 'app', relativePath);
  }
  return path.join(__dirname, relativePath);
}

// Get path to bundled PDF guides
function getGuidePath(filename) {
  if (app.isPackaged) {
    return path.join(process.resourcesPath, 'guides', filename);
  }
  // In dev, guides are in parent directory
  return path.join(__dirname, '..', 'guides', filename);
}

// Get Python / Node / npm executable paths (bundled): see runtime-paths.js.

// Check if kiro-cli is available (on Windows, check WSL).
// Resolution order: explicit NO_CODE_FRONTEND_BUILDER_KIRO_BIN override -> `which kiro-cli`
// (login shell, so the user's PATH/.bashrc applies) -> hardcoded fallback list.
// On success returns the absolute resolved path so it can be propagated to the
// Python backend via the NO_CODE_FRONTEND_BUILDER_KIRO_BIN env var (see
// startFlask in backend-process.js, wired through createBackendProcess above).
function checkKiroCli() {
  if (isWindows) {
    // On Windows, kiro-cli runs inside WSL. The resolved path is WSL-side
    // (e.g. /home/user/.local/bin/kiro-cli), not a Windows path.
    const override = process.env.NO_CODE_FRONTEND_BUILDER_KIRO_BIN;
    if (override) {
      log.info(`kiro-cli using NO_CODE_FRONTEND_BUILDER_KIRO_BIN override: ${override}`);
      return { available: true, useWsl: true, path: override };
    }
    // wsl.exe can emit UTF-16LE (interleaved NUL bytes) when piped — strip
    // them before parsing. A login shell can also print bashrc/motd noise
    // before the actual result, so extract the last line that looks like a
    // kiro-cli path rather than trusting the whole output.
    // wsl.exe can emit UTF-16LE (interleaved NUL bytes) when piped — strip
    // them before parsing. A login shell can also print bashrc/motd noise
    // before the real result, so take the last matching line rather than
    // trusting the whole output.
    //
    // SECURITY (CWE-78): every wsl.exe call below uses spawnSync with an argv
    // array and the default shell:false, so no Windows shell parses the command
    // and nothing is interpolated into a shell string. The two `bash -lc`
    // scripts are constant literals with no variable data; the fallback probes
    // pass each candidate path as its own argv element to `wsl.exe test`, never
    // through a shell, so a path containing shell metacharacters would be an
    // inert literal rather than an injection. $HOME is resolved inside WSL with
    // a dedicated call, not Node's os.homedir(): on Windows os.homedir() is the
    // Windows profile path, not the WSL user's home.
    const wslRun = (args, timeoutMs) => {
      const r = spawnSync('wsl.exe', args, {
        encoding: 'utf8',
        timeout: timeoutMs,
        windowsHide: true
      });
      if (r.error) throw r.error;
      if (r.status !== 0) {
        const stderr = (r.stderr || '').replace(/\0/g, '').trim();
        throw new Error(`wsl.exe exited ${r.status}${stderr ? `: ${stderr}` : ''}`);
      }
      return (r.stdout || '').replace(/\0/g, '').trim();
    };
    const lastLineMatching = (output, predicate) => {
      const lines = output.split('\n').map(l => l.trim()).filter(Boolean);
      for (let i = lines.length - 1; i >= 0; i--) {
        if (predicate(lines[i])) return lines[i];
      }
      return null;
    };
    const extractKiroPath = (output) =>
      lastLineMatching(output, l => l.startsWith('/') && l.includes('kiro-cli'));

    let lastError = null;

    // Resolve via a login shell so ~/.bashrc / ~/.profile PATH entries (where
    // the install script puts kiro-cli) are honored. A cold WSL VM can take
    // 20-30+ seconds to boot on the first wsl.exe invocation (longer under AV
    // scanning), so use a generous timeout and retry once: the retry hits a
    // warm VM even if the first attempt spent its whole budget booting it.
    for (let attempt = 1; attempt <= 2; attempt++) {
      try {
        const result = wslRun(['bash', '-lc', 'command -v kiro-cli || which kiro-cli'], 45000);
        const resolved = extractKiroPath(result);
        if (resolved) {
          log.info(`kiro-cli resolved in WSL: ${resolved}`);
          return { available: true, useWsl: true, path: resolved };
        }
      } catch (e) {
        lastError = e;
        log.warn(`kiro-cli WSL resolution attempt ${attempt}/2 failed: ${e.message}`);
      }
    }

    // Fallback: probe known install locations directly (the VM is warm by now).
    // $HOME is resolved inside WSL once, then each candidate is built in Node
    // and passed to `wsl.exe test -x <path>` as a single argv element — no
    // shell parses it. This replaces an earlier `bash -lc "... ${candidate}"`
    // form that interpolated the path into a shell string (CWE-78).
    try {
      const wslHome = lastLineMatching(
        wslRun(['bash', '-lc', 'echo "$HOME"'], 15000), l => l.startsWith('/'));
      if (wslHome) {
        const fallbacks = [`${wslHome}/.local/bin/kiro-cli`, `${wslHome}/.kiro/bin/kiro-cli`];
        for (const candidate of fallbacks) {
          const probe = spawnSync('wsl.exe', ['test', '-x', candidate], {
            timeout: 15000,
            windowsHide: true
          });
          if (!probe.error && probe.status === 0) {
            log.info(`kiro-cli found via fallback: ${candidate}`);
            return { available: true, useWsl: true, path: candidate };
          }
          if (probe.error) lastError = probe.error;
        }
      }
    } catch (e) {
      lastError = e;
    }

    return {
      available: false,
      useWsl: true,
      error: `kiro-cli not found in WSL${lastError ? ` — last error: ${lastError.message}` : ' PATH'}`
    };
  }

  // macOS/Linux
  const override = process.env.NO_CODE_FRONTEND_BUILDER_KIRO_BIN;
  if (override && fs.existsSync(override)) {
    log.info(`kiro-cli using NO_CODE_FRONTEND_BUILDER_KIRO_BIN override: ${override}`);
    process.env.PATH = `${path.dirname(override)}:${process.env.PATH}`;
    return { available: true, useWsl: false, path: override };
  }

  // Ask the user's login shell first, so the app runs the same kiro-cli as
  // their Terminal even when it lives outside the probed folders or an older
  // copy sits in one of them (see kiro-cli-path.js).
  const viaShell = findKiroCliViaLoginShell();
  if (viaShell) {
    process.env.PATH = `${path.dirname(viaShell.path)}:${process.env.PATH}`;
    log.info(`kiro-cli resolved via login shell (${viaShell.shell} ${viaShell.flags}): ${viaShell.path}`);
    return { available: true, useWsl: false, path: viaShell.path };
  }

  // Then `which`, with the app's own PATH.
  try {
    const resolved = execSync('which kiro-cli', { encoding: 'utf8', stdio: ['pipe', 'pipe', 'pipe'] }).trim();
    if (resolved) {
      log.info(`kiro-cli resolved via which: ${resolved}`);
      return { available: true, useWsl: false, path: resolved };
    }
  } catch {}

  // Fallback: probe known install locations directly.
  const possiblePaths = [
    '/usr/local/bin/kiro-cli',
    '/opt/homebrew/bin/kiro-cli',
    `${process.env.HOME}/.local/bin/kiro-cli`,
    `${process.env.HOME}/.kiro/bin/kiro-cli`,
    '/usr/bin/kiro-cli'
  ];
  for (const p of possiblePaths) {
    if (fs.existsSync(p)) {
      process.env.PATH = `${path.dirname(p)}:${process.env.PATH}`;
      log.info(`kiro-cli found via fallback: ${p}`);
      return { available: true, useWsl: false, path: p };
    }
  }

  return { available: false, useWsl: false };
}

// Check if WSL is installed (Windows only)
function checkWslInstalled() {
  if (!isWindows) return true;
  try {
    execSync('wsl.exe --status', { stdio: 'ignore' });
    return true;
  } catch {
    return false;
  }
}

// Set a recommended default model when none is configured — never overriding
// a model the user has chosen (any model kiro-cli supports). Users change
// models via: kiro-cli settings chat.defaultModel "<model>"
//
// Platform split: on Mac, kiro-cli reads ~/.kiro/settings/cli.json directly.
// On Windows, kiro-cli lives inside WSL and reads the LINUX-side config, so
// writing %USERPROFILE%\.kiro\... would be a no-op; the check-and-set must
// run inside WSL instead — fire-and-forget, because booting the WSL VM
// synchronously (15-30s cold start) must never block launch (see the wizard
// note near runWindowsSetupWizard's return).
function checkAndOfferModelSetup() {
  const RECOMMENDED_MODEL = 'claude-opus-4.8';

  if (isWindows) {
    // `kiro-cli settings <key>` exits 0 when the key is set, non-zero when
    // unset — so `||` applies the default only when nothing is configured.
    // Login shell (-l) so the user's PATH resolves kiro-cli. If kiro-cli
    // isn't installed yet, both commands fail silently and a later launch
    // applies the default once it exists.
    const script =
      `kiro-cli settings chat.defaultModel >/dev/null 2>&1 || ` +
      `kiro-cli settings chat.defaultModel ${RECOMMENDED_MODEL} >/dev/null 2>&1`;
    try {
      const child = spawn('wsl.exe', ['bash', '-lc', script], {
        detached: true,
        stdio: 'ignore'
      });
      child.on('error', () => {}); // WSL absent — point-of-use gates handle it
      child.unref();
    } catch {}
    return;
  }

  const kiroSettingsDir = path.join(process.env.HOME, '.kiro', 'settings');
  const cliConfigPath = path.join(kiroSettingsDir, 'cli.json');

  // Read current config
  let config = {};
  try {
    if (fs.existsSync(cliConfigPath)) {
      config = JSON.parse(fs.readFileSync(cliConfigPath, 'utf8'));
    }
  } catch {}

  if (config['chat.defaultModel']) {
    return; // User already has a model preference — never override it
  }

  // No model configured — set the recommended default
  try {
    fs.mkdirSync(kiroSettingsDir, { recursive: true });
    config['chat.defaultModel'] = RECOMMENDED_MODEL;
    fs.writeFileSync(cliConfigPath, JSON.stringify(config, null, 2));
    log.info('Set default model to', RECOMMENDED_MODEL);
  } catch (err) {
    // Recoverable: kiro-cli falls back to its own default model.
    log.warn('Failed to set model:', err);
  }
}



// Set up environment with bundled tools
function setupEnvironment() {
  const nodePath = path.dirname(getNodePath());
  const pythonPath = path.dirname(getPythonPath());
  
  // Add bundled tools to PATH (use ; on Windows, : on Unix)
  const pathSep = isWindows ? ';' : ':';
  process.env.PATH = `${nodePath}${pathSep}${pythonPath}${pathSep}${process.env.PATH}`;
  
  log.info('Platform:', process.platform);
  log.info('Node path:', nodePath);
  log.info('Python path:', pythonPath);
  log.debug('PATH:', process.env.PATH);
}

// ============================================================================
// APPLICATION MENU
// ============================================================================

function createApplicationMenu() {
  const template = [];
  
  // macOS app menu (required for proper About behavior)
  if (isMac) {
    template.push({
      label: app.name,
      submenu: [
        { role: 'about' },
        { type: 'separator' },
        { role: 'services' },
        { type: 'separator' },
        { role: 'hide' },
        { role: 'hideOthers' },
        { role: 'unhide' },
        { type: 'separator' },
        { role: 'quit' }
      ]
    });
  }
  
  // File menu
  template.push({
    label: 'File',
    submenu: [
      isMac ? { role: 'close' } : { role: 'quit' }
    ]
  });
  
  // Edit menu
  template.push({
    label: 'Edit',
    submenu: [
      { role: 'undo' },
      { role: 'redo' },
      { type: 'separator' },
      { role: 'cut' },
      { role: 'copy' },
      { role: 'paste' },
      { role: 'selectAll' }
    ]
  });
  
  // View menu
  template.push({
    label: 'View',
    submenu: [
      { role: 'reload' },
      { role: 'forceReload' },
      { role: 'toggleDevTools' },
      { type: 'separator' },
      { role: 'resetZoom' },
      { role: 'zoomIn' },
      { role: 'zoomOut' },
      { type: 'separator' },
      { role: 'togglefullscreen' }
    ]
  });
  
  // Window menu
  template.push({
    label: 'Window',
    submenu: [
      { role: 'minimize' },
      { role: 'zoom' },
      ...(isMac ? [
        { type: 'separator' },
        { role: 'front' }
      ] : [
        { role: 'close' }
      ])
    ]
  });
  
  // Help menu
  template.push({
    label: 'Help',
    submenu: [
      {
        label: 'About No-Code Frontend Builder',
        click: () => {
          dialog.showMessageBox(mainWindow, {
            type: 'info',
            title: 'About No-Code Frontend Builder',
            message: 'No-Code Frontend Builder',
            detail: `Version: ${app.getVersion()}.`,
            buttons: ['OK']
          });
        }
      },
      { type: 'separator' },
      {
        label: process.platform === 'win32' ? 'Windows User Guide' : 'macOS User Guide',
        click: () => {
          const guideFile = process.platform === 'win32' ? 'windows-user-guide.pdf' : 'macos-user-guide.pdf';
          const guidePath = getGuidePath(guideFile);
          if (fs.existsSync(guidePath)) {
            shell.openPath(guidePath);
          } else {
            dialog.showErrorBox('Guide Not Found', `Could not find: ${guidePath}`);
          }
        }
      },
    ]
  });
  
  const menu = Menu.buildFromTemplate(template);
  Menu.setApplicationMenu(menu);
}

// Create the main window
function createWindow() {
  // Paint the window in the builder's own theme from the first frame. The
  // preference lives in the backend's settings.json (next to the projects
  // folder); 'system' resolves through nativeTheme, which also drives the
  // macOS title bar via themeSource.
  const themePreference = readBuilderThemePreference(path.dirname(getProjectsDir()));
  nativeTheme.themeSource = themePreference;
  const resolvedTheme = resolveBuilderTheme(themePreference, nativeTheme.shouldUseDarkColors);
  const windowOptions = {
    width: 1400,
    height: 900,
    minWidth: 1000,
    minHeight: 700,
    backgroundColor: backgroundColorFor(resolvedTheme),
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false
    }
  };
  
  // macOS-specific title bar styling
  // Using default title bar to allow window dragging between monitors
  if (isWindows) {
    // Windows: use default frame or custom titlebar
    windowOptions.frame = true;
  }
  
  mainWindowCreated = true;
  mainWindow = new BrowserWindow(windowOptions);

  // Set up application menu
  createApplicationMenu();

  // Maximize window on startup (Mac and Windows)
  mainWindow.maximize();

  const indexPath = getAppPath('web-app/index.html');
  log.info('Loading:', indexPath);
  const appUrl = pathToFileURL(indexPath).toString();
  mainWindow.webContents.on('will-navigate', (event, navigationUrl) => {
    if (navigationUrl !== appUrl) {
      event.preventDefault();
    }
  });
  mainWindow.loadFile(indexPath);

  // Presentation mode uses HTML fullscreen. Unlike a browser, Electron has no
  // chrome that exits fullscreen on Escape, and while the (cross-origin)
  // preview iframe has keyboard focus the renderer never sees the keydown at
  // all. Relay the three presentation keys from the browser process, which
  // observes input for every frame, but only while HTML fullscreen is active.
  let htmlFullscreen = false;
  mainWindow.webContents.on('enter-html-full-screen', () => { htmlFullscreen = true; });
  mainWindow.webContents.on('leave-html-full-screen', () => { htmlFullscreen = false; });
  mainWindow.webContents.on('before-input-event', (_event, input) => {
    if (!htmlFullscreen || input.type !== 'keyDown') return;
    if (input.key !== 'Escape' && input.key !== 'ArrowLeft' && input.key !== 'ArrowRight') return;
    if (input.alt || input.control || input.meta || input.shift) return;
    mainWindow.webContents.send('presentation-key', input.key);
  });

  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (isLoopbackUrl(url)) {
      shell.openExternal(url);
    }
    return { action: 'deny' };
  });

  mainWindow.on('closed', () => {
    mainWindow = null;
  });
}

// App ready
// Windows Setup Wizard - guides users through WSL and kiro-cli installation
async function runWindowsSetupWizard() {
  // Step 1: Check WSL
  if (!checkWslInstalled()) {
    const response = dialog.showMessageBoxSync({
      type: 'info',
      title: 'Setup Required (Step 1 of 2)',
      message: 'Welcome to No-Code Frontend Builder! Let\'s get you set up.',
      detail: 'No-Code Frontend Builder needs Windows Subsystem for Linux (WSL) to run.\n\n' +
        'This is a one-time setup that takes about 5 minutes.\n\n' +
        'Click "Install WSL" to open PowerShell with the install command.\n' +
        'After installation completes, restart your computer and run No-Code Frontend Builder again.',
      buttons: ['Install WSL', 'I\'ll do it manually', 'Quit'],
      defaultId: 0
    });
    
    if (response === 0) {
      // Open PowerShell as admin with the install command
      try {
        // Create a helper script that runs the WSL install
        const setupScript = 
          'Start-Process powershell -Verb RunAs -ArgumentList \'-NoExit\', \'-Command\', ' +
          '\'Write-Host "Installing WSL..." -ForegroundColor Cyan; ' +
          'wsl --install; ' +
          'Write-Host ""; ' +
          'Write-Host "WSL installation complete!" -ForegroundColor Green; ' +
          'Write-Host "Please restart your computer, then run No-Code Frontend Builder again." -ForegroundColor Yellow; ' +
          'Write-Host ""; ' +
          'Write-Host "Press any key to close..." -ForegroundColor Gray; ' +
          '$null = $Host.UI.RawUI.ReadKey("NoEcho,IncludeKeyDown")\'';
        // The command is passed inline as -EncodedCommand. The previous
        // version wrote it to a fixed-name .ps1 in %TEMP% and ran it with
        // -ExecutionPolicy Bypass; any same-user process (including the
        // --trust-all-tools agent this app spawns) could replace that file
        // between write and spawn, and the user would then approve the
        // attacker's command at the UAC prompt.
        spawn('powershell.exe', powershellEncodedCommandArgs(setupScript), {
          detached: true,
          stdio: 'ignore'
        });
        
        dialog.showMessageBoxSync({
          type: 'info',
          title: 'WSL Installation Started',
          message: 'A PowerShell window will open to install WSL.',
          detail: 'After installation:\n\n' +
            '1. Restart your computer\n' +
            '2. Run No-Code Frontend Builder again\n' +
            '3. We\'ll continue with the next setup step',
          buttons: ['OK']
        });
      } catch (err) {
        dialog.showMessageBoxSync({
          type: 'info',
          title: 'Manual Installation Required',
          message: 'Please install WSL manually:',
          detail: '1. Open PowerShell as Administrator\n' +
            '2. Run: wsl --install\n' +
            '3. Restart your computer\n' +
            '4. Run No-Code Frontend Builder again',
          buttons: ['OK']
        });
      }
    } else if (response === 1) {
      shell.openExternal('https://learn.microsoft.com/en-us/windows/wsl/install');
    }
    return false;
  }
  
  // Step 2: Check if WSL has a distro installed
  let hasDistro = false;
  try {
    const result = execSync('wsl.exe -l -q', { encoding: 'utf8', stdio: ['pipe', 'pipe', 'pipe'] });
    hasDistro = result.trim().length > 0 && !result.includes('no installed distributions');
  } catch {
    hasDistro = false;
  }
  
  if (!hasDistro) {
    const response = dialog.showMessageBoxSync({
      type: 'info',
      title: 'Setup Required (Step 2 of 2)',
      message: 'WSL is installed, but no Linux distribution found.',
      detail: 'Let\'s install Ubuntu (recommended).\n\n' +
        'Click "Install Ubuntu" to continue.\n' +
        'This will download and set up Ubuntu in WSL.',
      buttons: ['Install Ubuntu', 'I\'ll do it manually', 'Quit'],
      defaultId: 0
    });
    
    if (response === 0) {
      try {
        spawn('wsl.exe', ['--install', '-d', 'Ubuntu'], { detached: true, stdio: 'ignore' });
        dialog.showMessageBoxSync({
          type: 'info',
          title: 'Ubuntu Installation Started',
          message: 'Ubuntu is being installed.',
          detail: 'A window will open to complete the setup.\n\n' +
            'After Ubuntu finishes installing:\n' +
            '1. Create a username and password when prompted\n' +
            '2. Close the Ubuntu window\n' +
            '3. Run No-Code Frontend Builder again',
          buttons: ['OK']
        });
      } catch (err) {
        dialog.showMessageBoxSync({
          type: 'info',
          title: 'Manual Installation Required',
          message: 'Please install Ubuntu manually:',
          detail: 'Run this in PowerShell:\n\nwsl --install -d Ubuntu\n\n' +
            'Then restart No-Code Frontend Builder.',
          buttons: ['OK']
        });
      }
    } else if (response === 1) {
      shell.openExternal('https://learn.microsoft.com/en-us/windows/wsl/install');
    }
    return false;
  }
  
  // NOTE: kiro-cli presence is deliberately NOT checked at startup. Doing so
  // required booting the WSL VM synchronously (15-30s cold start), which both
  // delayed launch and produced false "not installed" dialogs when the probe
  // timed out mid-boot. The backend verifies kiro-cli at the point of use
  // (GET /api/kiro/auth-status + the gates on build/chat endpoints) and the
  // UI shows install/sign-in instructions with a "Check Again" retry there.
  return true; // WSL + distro checks passed
}

// One running copy: a second launch focuses the first window and exits
// before it can touch the first copy's backend or dev servers.
const hasInstanceLock = claimSingleInstance(app, () => mainWindow);
if (!hasInstanceLock) app.quit();

app.whenReady().then(async () => {
  if (!hasInstanceLock) return;

  // Set up permission handler for media devices
  setupPermissionHandler();
  setupBackendRequestAuth();
  
  // Set up bundled tools in PATH
  setupEnvironment();
  
  // On Windows, run the setup wizard
  if (isWindows) {
    const setupComplete = await runWindowsSetupWizard();
    if (!setupComplete) {
      app.quit();
      return;
    }
  }

  // Check if this is first launch and offer to set recommended model
  checkAndOfferModelSetup();

  // Kill any orphaned Flask processes from previous runs
  backend.killOrphanedProcesses();

  // Start Flask backend
  backend.startFlask();

  try {
    await backend.waitForFlask();
    log.info('Flask is ready');

    // Create the main application window after the local backend is ready.
    createWindow();

  } catch (err) {
    dialog.showErrorBox('Startup Error', err.message);
    app.quit();
  }
});

app.on('window-all-closed', () => {
  if (!hasInstanceLock) return;
  // Do not quit before the main window has been created. Guard on a
  // created-flag, not the reference: the window's own 'closed' handler nulls
  // mainWindow BEFORE this event fires, which used to make this a no-op and
  // leave Flask + project dev servers running headless after window close.
  if (!mainWindowCreated) return;
  backend.killAllProjectDevServers();
  backend.killFlaskProcess();
  app.quit();
});

app.on('activate', () => {
  if (hasInstanceLock && mainWindow === null) {
    createWindow();
  }
});

app.on('before-quit', () => {
  if (!hasInstanceLock) return;
  backend.killAllProjectDevServers();
  backend.killFlaskProcess();
});

