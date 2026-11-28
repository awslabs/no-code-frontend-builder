# No-Code Frontend Builder repository

No-Code Frontend Builder is an Electron no-code UI builder powered by
`kiro-cli`. Users describe an application and receive a previewable React
prototype with source code they can continue editing.

This is sample, non-production software released under Apache-2.0. Treat
security, a small product surface, reproducible builds, and reviewable
behavior as requirements for every change.

## Repository map

Authoritative source:

- `backend/`: Flask backend. `app.py` holds the routes; each `*_service.py`
  owns one feature. `code_validator/` runs the post-build reflection checks,
  and `trusted_parser/` is the application-owned JSX parser (a small Node
  project; build it before running the backend).
- `backend/tests/`: `unit/` and `integration/`, with shared fixtures in
  `conftest.py`. Run from `backend/`; tests are never packaged.
- `web-app/src/`: React, TypeScript, and Vite renderer (`components/`,
  `hooks/`, `lib/`). Tests are in `web-app/tests/`.
- `desktop/`: Electron shell. `main.js` (main process), `preload.js`
  (renderer bridge), `backend-process.js` (Flask lifecycle), `capture.js`,
  `ipc-handlers.js`, `security-utils.js`, `single-instance.js`; tests are in
  `desktop/tests/`.
- `desktop/build.sh`, `desktop/build-win.ps1`,
  `desktop/packaging-manifest.json`: packaging. `desktop/scripts/stage.sh`
  stages the web app, backend, template, prompts, starters and legal notices
  into `desktop/` for `npm start` and packaged builds.
- `template/frontend-template/`: the project copied into every generated app,
  including the `ncfb-*` preview plugins.
- `prompt/`: Kiro generation prompts. `starters/`: starter project
  definitions.
- `guides/`: macOS and Windows user guides (Markdown sources and rendered
  PDFs). Maintainers regenerate the PDFs from the Markdown sources.
- `.github/`: CI workflows, Dependabot configuration, and
  `scripts/check-lockfile-registry.mjs`.

Generated packaging copies (not committed; gitignored):

- `desktop/web-app/`, `desktop/backend/`, `desktop/template/`,
  `desktop/prompt/`, `desktop/starters/`, `desktop/legal/`

`desktop/scripts/stage.sh` creates them from the authoritative sources; it is
run by `desktop/build.sh` and by `npm start` in `desktop/`. Never edit or
commit them. Change the authoritative source and restage
(`npm run stage --prefix desktop`).

Generated user projects live outside the application source tree.

## Kiro CLI constraints

- Keep Kiro CLI sign-in separate from application startup. The app may launch
  while signed out and must check authentication only before Kiro-powered
  operations.
- Route every Kiro CLI invocation through `build_kiro_command()` in
  `backend/kiro_cli.py`.
- On Windows, Kiro CLI runs inside WSL and reads the Linux-side
  `~/.kiro/settings/cli.json`.
- Never add synchronous WSL calls at Electron startup. A cold WSL VM can take
  15-30 seconds. Startup work must remain fire-and-forget.
- Preserve model choice. Do not overwrite an existing user default.
- Treat prompts and generated code as untrusted input. Keep command arguments
  structured and avoid shell-string interpolation.

## Security baseline

- Bind Flask explicitly to loopback with debug mode disabled.
- Authenticate Electron-to-Flask requests with a random per-launch secret.
- Restrict CORS to required renderer and development origins.
- Keep Electron `contextIsolation` enabled and `nodeIntegration` disabled.
- Expose the minimum required preload API and validate every IPC argument.
- Restrict external URL opening by protocol and expected destination.
- Restrict camera and microphone permissions by requesting origin.
- Resolve and normalize filesystem paths before containment checks. Do not use
  string-prefix checks for path security.
- Validate uploaded file type and size before writing to disk.
- Avoid `shell=True`, `exec`, and interpolated shell commands. Prefer argument
  arrays, `execFile`, and stdin.
- Do not download or install mutable dependencies when the packaged
  application starts.
- Generated applications are untrusted local processes. Do not grant them
  privileged Electron APIs or implicit access to host credentials.

## Dependencies and reproducibility

- Keep dependency manifests and lockfiles aligned.
- Use `npm ci` for application builds.
- Keep Python dependencies fully pinned and make the reviewed requirements file
  authoritative.
- Verify checksums for downloaded Node and Python runtimes.
- Do not suppress dependency installation or verification failures.
- Remove unused dependencies instead of carrying unnecessary licence and
  vulnerability surface.
- Use a supported Electron major and address known High or Critical
  vulnerabilities before release.
- Generate third-party notices from the final clean dependency closure and
  packaged runtimes, not from a developer's working environment.

## Build and packaging

- Run packaged builds from `desktop/`.
- Build Windows first and macOS second. The builds share
  `python-standalone/` and `node-standalone/`; never run them concurrently.
- Use identical web-app bundle hashes across platforms as a reproducibility
  check.
- Verify minified bundle content with `grep -o <pattern> | wc -l`, not
  `grep -c`.
- Run `py_compile` only on copies outside a signed `.app`; creating
  `__pycache__` inside the bundle breaks its signature. For the same reason
  the backend is started with `PYTHONDONTWRITEBYTECODE=1`
  (`desktop/backend-process.js`); keep it.
- Never commit packaged installers, downloaded runtimes, build directories, or
  signing material to source control.

## Naming and required files

- Product name: `No-Code Frontend Builder`.
- Repository and package identifier: `no-code-frontend-builder`.
- Describe the project as sample, non-production software that requires
  additional security testing before production use.
- Keep `LICENSE`, `NOTICE`, `THIRD_PARTY_LICENSES.md`, `CONTRIBUTING.md`,
  `CODE_OF_CONDUCT.md`, `SECURITY.md`, and the README's Security section
  present and current. Link the README to the private reporting instructions.
- Keep the required dateless copyright and SPDX license headers on
  first-party source and test files.

## Review and testing

Tests must cover:

- App startup while Kiro CLI is missing or signed out.
- Project lifecycle.
- Build, reflection, and chat flows.
- Import and export path safety.
- Screenshot validation.
- Snapshot restore.
- Local API authentication.
- IPC, external URL, and permission restrictions.

Before a release:

1. Run backend unit and integration tests.
2. Run frontend lint and production build.
3. Run Electron tests.
4. Build clean Windows and macOS packages sequentially.
5. Smoke-test the main user workflows.
6. Run the dependency, licence, and secret scanners and fix High and Critical
   findings.

## Working style

- Present a plan before non-trivial changes.
- Keep each change scoped to one concern.
- Use existing patterns unless they conflict with the security baseline.
- Add focused tests with each behavior change.
- Commit coherent workstreams separately with detailed messages.
- Keep generated bundle refreshes separate from authoritative source changes.
- Report skipped tests, scan failures, signing failures, and unresolved review
  findings explicitly.
