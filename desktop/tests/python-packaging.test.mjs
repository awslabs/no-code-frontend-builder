// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// The app ships a copy of python-standalone/: the standalone CPython runtime
// plus the backend's dependencies. The build installs those dependencies with
// the runtime's own pip, but nothing in the app runs pip, so the
// extraResources filter leaves pip out of the copy: its launchers, the pip
// package (with the packages it vendors) and the pip wheel ensurepip installs
// from. It also leaves out site-packages/bin/: `pip install --target` writes
// console-script launchers there (flask) whose first line names the build
// folder's interpreter, and nothing runs them, because the app starts the
// backend with `python app.py`. This copies small Mac-layout and
// Windows-layout Python trees through electron-builder's own extraResources
// matching and copying, and checks that exactly those files are left out.

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { dirname, join, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const DESKTOP = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const { copyFiles, getFileMatchers } = require('app-builder-lib/out/fileMatcher.js');
const { build } = JSON.parse(readFileSync(join(DESKTOP, 'package.json'), 'utf8'));

// Kept: the interpreter, the standard library (including pipes.py and the
// ensurepip and venv modules, whose names start like pip's) and the backend's
// dependencies.
const KEPT = {
  mac: [
    'bin/pydoc3.12',
    'bin/python3.12',
    'lib/python3.12/ensurepip/__init__.py',
    'lib/python3.12/pipes.py',
    'lib/python3.12/site-packages/README.txt',
    'lib/python3.12/site-packages/flask-3.1.3.dist-info/METADATA',
    'lib/python3.12/site-packages/flask/__init__.py',
    'lib/python3.12/venv/__init__.py',
  ],
  windows: [
    'Lib/ensurepip/__init__.py',
    'Lib/pipes.py',
    'Lib/site-packages/README.txt',
    'Lib/site-packages/flask/__init__.py',
    'Lib/venv/__init__.py',
    'Scripts/.empty',
    'python.exe',
  ],
};

// Left out: everything that belongs to pip, and the console-script launchers
// in site-packages/bin/ (flask.exe on Windows when build-win.ps1 installs with
// `pip install --target`).
const DROPPED = {
  mac: [
    'bin/pip',
    'bin/pip3',
    'bin/pip3.12',
    'lib/python3.12/ensurepip/_bundled/pip-24.2-py3-none-any.whl',
    'lib/python3.12/site-packages/bin/flask',
    'lib/python3.12/site-packages/pip-24.1.2.dist-info/LICENSE.txt',
    'lib/python3.12/site-packages/pip/__init__.py',
    'lib/python3.12/site-packages/pip/_vendor/certifi/cacert.pem',
    'lib/python3.12/site-packages/pip/_vendor/distlib/w64.exe',
  ],
  windows: [
    'Lib/ensurepip/_bundled/pip-24.2-py3-none-any.whl',
    'Lib/site-packages/bin/flask.exe',
    'Lib/site-packages/pip-24.1.2.dist-info/LICENSE.txt',
    'Lib/site-packages/pip/__init__.py',
    'Lib/site-packages/pip/_vendor/certifi/cacert.pem',
  ],
};

function writeTree(root, files) {
  for (const rel of files) {
    mkdirSync(dirname(join(root, rel)), { recursive: true });
    writeFileSync(join(root, rel), rel);
  }
}

function listFiles(dir) {
  return readdirSync(dir, { withFileTypes: true }).flatMap(entry => {
    const full = join(dir, entry.name);
    return entry.isDirectory()
      ? listFiles(full).map(rel => `${entry.name}/${rel}`)
      : [entry.name];
  });
}

for (const [layout, platformOptions] of [['mac', build.mac], ['windows', build.win]]) {
  test(`the packaged Python leaves out pip and the script launchers (${layout} layout)`, async () => {
    const project = mkdtempSync(join(tmpdir(), 'python-packaging-'));
    try {
      const source = join(project, 'python-standalone');
      writeTree(source, [...KEPT[layout], ...DROPPED[layout]]);
      const resources = join(project, 'out', 'Resources');
      // The same options electron-builder's packager passes for extraResources.
      const matchers = getFileMatchers(build, 'extraResources', resources, {
        customBuildOptions: platformOptions ?? {},
        globalOutDir: join(project, 'out'),
        defaultSrc: project,
        macroExpander: pattern => pattern,
      }).filter(matcher => matcher.from === source);
      assert.equal(matchers.length, 1, 'one extraResources entry copies python-standalone');
      assert.equal(relative(resources, matchers[0].to), 'python');

      await copyFiles(matchers, null);

      assert.deepEqual(listFiles(join(resources, 'python')).sort(), [...KEPT[layout]].sort());
    } finally {
      rmSync(project, { recursive: true, force: true });
    }
  });
}
