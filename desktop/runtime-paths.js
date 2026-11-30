// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

const path = require('path');
const fs = require('fs');

/**
 * Resolution of the bundled runtime executables (Python, Node, npm) used to
 * launch the Flask backend and generated-project dev servers.
 *
 * Layout contract (kept in sync with build.sh / build-win.ps1 and the
 * `extraResources` mapping in package.json):
 *
 *   - Packaged, Windows:  <resources>/python/python.exe, <resources>/node/node.exe,
 *     <resources>/node/npm.cmd  (Windows archives unpack flat).
 *   - Packaged, macOS:    <resources>/python/bin/python3, <resources>/node/bin/node,
 *     <resources>/node/bin/npm  (POSIX archives keep their bin/ prefix).
 *   - Development:        the same executable layout under desktop/python-standalone
 *     and desktop/node-standalone if a prior packaged build left them behind,
 *     otherwise a bare command name to be found on PATH.
 *
 * Packaged resolution never probes the filesystem: the installer either laid
 * the runtime down or the app is broken, and returning the expected path keeps
 * the failure visible at spawn time. Development resolution probes exactly one
 * bundled candidate before falling back to PATH.
 */

// Per-runtime differences, consumed by resolveRuntimePath(). `windowsParts`
// and `posixParts` are path segments below the runtime directory; they are the
// same in packaged and development layouts, only the base directory differs.
const RUNTIME_SPECS = {
  python: {
    packagedDir: 'python',
    devDir: 'python-standalone',
    windowsParts: ['python.exe'],
    posixParts: ['bin', 'python3'],
    windowsFallback: 'python',
    posixFallback: 'python3',
  },
  node: {
    packagedDir: 'node',
    devDir: 'node-standalone',
    windowsParts: ['node.exe'],
    posixParts: ['bin', 'node'],
    windowsFallback: 'node',
    posixFallback: 'node',
  },
  npm: {
    packagedDir: 'node',
    devDir: 'node-standalone',
    windowsParts: ['npm.cmd'],
    posixParts: ['bin', 'npm'],
    windowsFallback: 'npm',
    posixFallback: 'npm',
  },
};

// Default for the `packaged` option. Inside the Electron main process
// require('electron') returns the real API and this reads app.isPackaged,
// exactly as the inlined resolvers in main.js did. Under plain Node (tests),
// the electron package exports a binary path string instead, so `app` is
// undefined and this safely reports "not packaged".
function defaultIsPackaged() {
  try {
    const { app } = require('electron');
    return Boolean(app && app.isPackaged);
  } catch {
    return false;
  }
}

/**
 * Shared resolver. Injection points exist so tests can exercise every
 * platform/packaging branch without Electron or a real runtime layout; the
 * defaults reproduce the production environment.
 *
 * @param {object} spec one of RUNTIME_SPECS
 * @param {object} [options]
 * @param {string} [options.platform] process.platform value ('win32', 'darwin', ...)
 * @param {boolean} [options.packaged] Electron app.isPackaged
 * @param {string} [options.resourcesRoot] process.resourcesPath when packaged
 * @param {string} [options.devRoot] directory holding *-standalone dirs in development
 * @param {(p: string) => boolean} [options.exists] existence probe for dev candidates
 * @returns {string} absolute executable path, or a bare command name for PATH lookup
 */
function resolveRuntimePath(spec, options = {}) {
  const {
    platform = process.platform,
    packaged = defaultIsPackaged(),
    resourcesRoot = process.resourcesPath,
    devRoot = __dirname,
    exists = fs.existsSync,
  } = options;

  const windows = platform === 'win32';
  const parts = windows ? spec.windowsParts : spec.posixParts;

  if (packaged) {
    return path.join(resourcesRoot, spec.packagedDir, ...parts);
  }

  const bundled = path.join(devRoot, spec.devDir, ...parts);
  if (exists(bundled)) {
    return bundled;
  }
  return windows ? spec.windowsFallback : spec.posixFallback;
}

// Get Python executable path (bundled)
function getPythonPath(options) {
  return resolveRuntimePath(RUNTIME_SPECS.python, options);
}

// Get Node.js executable path (bundled)
function getNodePath(options) {
  return resolveRuntimePath(RUNTIME_SPECS.node, options);
}

// Get npm path (bundled with node)
function getNpmPath(options) {
  return resolveRuntimePath(RUNTIME_SPECS.npm, options);
}

/**
 * Whether `dir` may be added to PATH as a bundled runtime directory: a fully
 * qualified path that stays a single PATH entry. A bare fallback command
 * ('node', 'python3') has dirname '.', which as a PATH entry means "the
 * current directory"; that, an empty entry, any other relative path, a
 * drive-relative or rooted-without-drive Windows path, and a directory whose
 * name contains the PATH delimiter (which would split into extra entries) are
 * all refused.
 *
 * @param {string} dir candidate directory
 * @param {string} [platform] process.platform value
 * @returns {boolean}
 */
function isBundledPathDir(dir, platform = process.platform) {
  if (typeof dir !== 'string' || dir === '') return false;
  if (platform === 'win32') {
    // C:\... or a UNC / extended-length path (\\server\share\..., \\?\C:\...).
    return !dir.includes(';') && /^(?:[A-Za-z]:[\\/]|[\\/]{2}[^\\/])/.test(dir);
  }
  return !dir.includes(':') && path.posix.isAbsolute(dir);
}

/**
 * PATH with the bundled runtime directories in `dirs` placed first, in order,
 * ahead of `inheritedPath`, which is kept exactly as it was. Directories that
 * fail isBundledPathDir are left out, so a runtime that is not bundled is
 * found through the inherited PATH alone. With nothing to add, `inheritedPath`
 * comes back unchanged (including undefined); a missing or empty inherited
 * PATH gains no trailing separator, which would be an empty entry.
 *
 * @param {string[]} dirs runtime directories, highest precedence first
 * @param {string|undefined} inheritedPath current PATH value
 * @param {object} [options]
 * @param {string} [options.platform] process.platform value; selects ';' or ':'
 * @returns {string|undefined}
 */
function prependBundledPathDirs(dirs, inheritedPath, options = {}) {
  const { platform = process.platform } = options;
  const delimiter = platform === 'win32' ? ';' : ':';
  const bundled = dirs.filter((dir) => isBundledPathDir(dir, platform));
  if (bundled.length === 0) return inheritedPath;
  if (inheritedPath === undefined || inheritedPath === null || inheritedPath === '') {
    return bundled.join(delimiter);
  }
  return [...bundled, inheritedPath].join(delimiter);
}

module.exports = {
  getNodePath,
  getNpmPath,
  getPythonPath,
  isBundledPathDir,
  prependBundledPathDirs,
};
