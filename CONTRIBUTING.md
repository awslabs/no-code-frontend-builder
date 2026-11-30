# Contributing

Thanks for contributing to No-Code Frontend Builder. This project is sample,
non-production desktop software that helps users generate and iterate on local
React frontend prototypes.

## Scope

Keep changes within the public product boundary:

- Frontend-only project generation and local preview
- Local project management, screenshots, history, architecture, and ZIP export
- Point-of-use Kiro CLI authentication

Keep the app local-first: do not add telemetry, hosted services, cloud
deployment, account sign-in beyond Kiro CLI's own, credential collection, or
dependencies on private services.

## Bugs and Feature Requests

Search [GitHub Issues](https://github.com/awslabs/no-code-frontend-builder/issues)
before opening a new issue. For a bug, include the app version or commit, OS,
what you tried, and what happened. For a feature, describe the user workflow
it would improve. Discuss broad product changes there before implementing them.
Report suspected vulnerabilities **privately** as described in [SECURITY.md](SECURITY.md).

## Before You Start

- Follow the [Amazon Open Source Code of Conduct](CODE_OF_CONDUCT.md).
- Do not include credentials, tokens, private keys, customer data, employee
  data, or local project contents in issues, commits, tests, or screenshots.
- Treat prompts, imported projects, and generated code as untrusted input.
- `desktop/web-app/`, `desktop/backend/`, `desktop/template/`,
  `desktop/prompt/`, `desktop/starters/` and `desktop/legal/` are generated
  and gitignored. Do not edit or commit them; update the authoritative source.
  `npm run stage --prefix desktop` (also run by `npm start` and `build.sh`)
  recreates them.

## Development Setup

Use Node.js 24 and Python 3.12 to match CI. From the repository root,
install the application dependencies from committed lockfiles:

```bash
npm ci --prefix web-app
npm ci --prefix desktop
npm ci --prefix backend/trusted_parser --ignore-scripts
npm run build --prefix backend/trusted_parser
```

The backend uses the pinned, application-owned JSX parser for source edits and
route discovery. Rebuild it after changing `backend/trusted_parser/`. Its
generated `dist/` directory is not committed; both desktop build scripts install,
build, and package the parser automatically. Runtime parsing never installs or
loads a generated project's dependencies or configuration.

The build step also records the absolute path of the Node that ran it in
`dist/node-runtime.json`. A source checkout uses that runtime because the
backend deliberately never searches `PATH` for Node. The record is
machine-specific, ignored by Git, and not packaged; packaged apps always use
their bundled Node. If you move or reinstall Node, run the build again.

Create a Python environment and install the reviewed backend lock:

```bash
python3.12 -m venv backend/.venv
. backend/.venv/bin/activate
python -m pip install --require-hashes -r backend/requirements.txt
```

Install the backend development tools (pytest, ruff, mypy and pip-audit) into
the same environment from their own hash lock. Do not add them to
`backend/requirements.in` or the hash-locked `backend/requirements.txt`, which
describe the packaged runtime:

```bash
python -m pip install --require-hashes -r backend/requirements-dev.txt
```

To change a development tool, edit `backend/requirements-dev.in` and recompile
`backend/requirements-dev.txt` from the repository root with the `pip-compile`
command recorded in its header. Both locks are resolved for Python 3.12 on
macOS and Linux.

With the virtual environment active, start the Electron app on macOS with
`npm start --prefix desktop`. For renderer development with live reload,
follow the [two-terminal instructions](README.md#browser-development).

The Electron main process logs to the console streams through
`desktop/logger.js`: one line per event, tagged with a timestamp, a level and
the emitting module. `DEBUG` lines are hidden by default; start the app with
`--verbose` (`npm start --prefix desktop -- --verbose`, or pass `--verbose` to
the packaged executable) or set `NO_CODE_FRONTEND_BUILDER_VERBOSE=1` to see
them. Nothing is written to a log file. When adding a log call, take the
logger from the module's injected dependencies (`createBackendProcess` and
`registerIpcHandlers` accept a `logger`) so tests can capture it, and never log
the per-launch API token or other secrets.

## Validation

Run checks appropriate to the changed surface before opening a pull request:

```bash
npm run build --prefix web-app
npm test --prefix desktop
```

For frontend changes, install Chromium for the Playwright version pinned in
`web-app/`, then run the same checks as CI:

```bash
(cd web-app && npx playwright install chromium)
npm test --prefix web-app
npm run test:typecheck --prefix web-app
npm run lint --prefix web-app
```

`npm test` runs both unit and browser regressions. For a faster local loop,
use `npm run test:unit --prefix web-app`. On a Linux host that lacks Chromium
system libraries, use `npx playwright install --with-deps chromium` in `web-app/`.

For backend changes, run the unit and integration suites, the linter, and the
type checker from `backend/` (the tool configuration lives in
`backend/pyproject.toml` and is picked up from there). Tests live in
`backend/tests/unit/` and `backend/tests/integration/`; shared fixtures are in
`backend/tests/conftest.py`:

```bash
cd backend
python -m pytest -q
python -m ruff check .
python -m mypy .
```

For dependency changes, run `npm audit` in `web-app/`, `desktop/`,
`backend/trusted_parser/`, and `template/frontend-template/`. Include
development dependencies in this local check: users install the template's
build tools when they run a generated project. From the repository root,
with the Python development environment active, also run
`pip-audit --disable-pip -r backend/requirements.txt -r backend/requirements-dev.txt`
(pip-audit comes from the development lock).
If you add or update a dependency, say so in the pull request: maintainers
regenerate `THIRD_PARTY_LICENSES.md` before each release. The same applies to
third-party source copied into the tree, such as the shadcn/ui components in
`web-app/src/components/ui/`: keep the upstream copyright and license in the
copied file's header, mark your changes as modifications (see the existing
components), and name the source in the pull request.

Every dependency must come from a public registry, so that anyone can build
this project reproducibly from the committed lockfiles. The three JavaScript
packages each pin `registry=https://registry.npmjs.org/` in a local `.npmrc`
so an install cannot silently resolve through a private mirror configured at
the user or machine level; `package-lock.json` should contain no `resolved`
URL pointing anywhere else. Python requirements are compiled against
`https://pypi.org/simple` with hashes and without emitting an index URL (see
the header of `backend/requirements.txt`). The generated-project template
(`template/frontend-template/`) commits its lockfile too. Its `package.json`
pins direct dependencies; its lockfile pins transitive dependencies and is
copied into every new project. It has no `.npmrc` registry pin, since
generated projects are the user's own and may be built behind a corporate mirror; npm rewrites
the lockfile's public-registry URLs to the configured mirror on install. The
app runs `npm install` in generated projects (not `npm ci`) because they add
dependencies during implementation, and `npm install` honours the lockfile
and extends it. When you bump a template pin, regenerate the lockfile
(`npm install --package-lock-only --registry=https://registry.npmjs.org`)
and commit both.

Continuous integration (`.github/workflows/ci.yml`) runs the backend suite
with ruff and mypy, the web-app lint/type-check/tests/build, the Electron
tests, and dependency checks. CI runs `npm audit --omit=dev` for the
renderer, desktop, and trusted parser, audits both Python locks, and checks
the public registry URLs in all four JavaScript lockfiles. The registry
check is not a vulnerability audit of the template.

Packaged builds must use the supported build scripts in `desktop/`. Application
dependencies use `npm ci`; do not replace generated-project `npm install`
behavior with `npm ci`, because generated projects may intentionally add
dependencies during implementation.

## Pull Requests

Create a topic branch in your fork, commit your changes there, and open a
pull request targeting `main` in `awslabs/no-code-frontend-builder`.
Maintainers can also use a topic branch in the repository. Changes to `main`
go through pull requests; do not push to it directly.

- Keep each pull request focused on one behavior or reviewable concern.
- Explain user-visible behavior, security implications, and validation in the
  pull request description.
- Add focused regression coverage for changed security boundaries, filesystem
  handling, IPC, or Kiro CLI behavior.

## Reporting Security Issues

Follow [SECURITY.md](SECURITY.md) to report a vulnerability privately.
Do not include vulnerability details in a public issue or pull request.

## License

By contributing, you agree that your contributions are licensed under the
[Apache License 2.0](LICENSE).
