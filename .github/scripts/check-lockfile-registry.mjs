// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// Asserts that every dependency in the committed application lockfiles was
// resolved from the public npm registry. CONTRIBUTING.md promises that anyone
// can rebuild this project from the committed lockfiles; a "resolved" URL
// pointing at a private mirror would silently break that promise for everyone
// outside that mirror. Run from the repository root:
//
//   node .github/scripts/check-lockfile-registry.mjs
//
// The generated-project template lockfile is checked as well: it is copied
// into every new project, and npm rewrites public-registry URLs to whatever
// mirror the user has configured, so a public URL is the portable one.

import { readFileSync } from 'node:fs'

const PUBLIC_REGISTRY = 'https://registry.npmjs.org/'

// The committed lockfiles. Keep this list explicit so a stray local lockfile
// can never be picked up by accident.
const LOCKFILES = [
  'web-app/package-lock.json',
  'desktop/package-lock.json',
  'backend/trusted_parser/package-lock.json',
  'template/frontend-template/package-lock.json',
]

let failures = 0

for (const lockfile of LOCKFILES) {
  const lock = JSON.parse(readFileSync(lockfile, 'utf8'))
  const packages = lock.packages ?? {}
  for (const [name, entry] of Object.entries(packages)) {
    // The root package ("") and workspace links carry no registry URL.
    if (typeof entry?.resolved !== 'string') continue
    if (!entry.resolved.startsWith(PUBLIC_REGISTRY)) {
      failures += 1
      console.error(
        `FAIL: ${lockfile}: "${name || '(root)'}" resolved from a ` +
          `non-public registry: ${entry.resolved}`,
      )
    }
  }
}

if (failures > 0) {
  console.error(
    `\n${failures} lockfile entr${failures === 1 ? 'y' : 'ies'} resolved ` +
      `outside ${PUBLIC_REGISTRY}. Reinstall against the public registry ` +
      `(each package pins it in a local .npmrc) and commit the lockfile.`,
  )
  process.exit(1)
}

console.log(
  `OK: every resolved URL in ${LOCKFILES.length} lockfiles starts with ` +
    PUBLIC_REGISTRY,
)
