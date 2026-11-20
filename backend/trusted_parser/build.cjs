// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

const fs = require('node:fs');
const path = require('node:path');
const manifest = require('./package.json');
const parser = require('./node_modules/@babel/parser/package.json');

if (parser.version !== manifest.dependencies['@babel/parser']) {
  throw new Error('Install the pinned parser with npm ci before building');
}

// Babel's parser has no runtime dependencies. Package it outside node_modules,
// which the desktop build deliberately excludes from application resources.
const output = path.join(__dirname, 'dist');
fs.mkdirSync(output, { recursive: true });
for (const [source, target] of [
  ['runner.cjs', 'runner.cjs'],
  ['node_modules/@babel/parser/lib/index.js', 'babel-parser.cjs'],
  ['node_modules/@babel/parser/LICENSE', 'babel-parser.LICENSE'],
]) {
  fs.copyFileSync(path.join(__dirname, source), path.join(output, target));
}

// Development checkouts have no bundled runtime, and the backend never searches
// PATH (a generated project's node_modules/.bin could shadow it). Record the
// Node that ran this trusted setup step so source-mode parsing uses it. The
// file is machine-specific, git-ignored with dist/, and not packaged.
fs.writeFileSync(path.join(output, 'node-runtime.json'),
  `${JSON.stringify({ node: process.execPath }, null, 2)}\n`);
