# No-Code Frontend Builder

> **For local prototyping only. Do not use the builder in production.**
> Builds and previews run with your user account's permissions, not in a sandbox.
> Before deploying a generated app, review its source and dependencies, test it,
> and address any security issues. See [Security](#security) for details.

No-Code Frontend Builder is a desktop app for turning a product idea or
specification into a working React frontend. Use it when you want to try a
workflow, compare layouts, or give engineering more than a written description
of a screen. Kiro CLI generates the frontend. The builder runs it in a local
preview where you can request changes, point to the element you mean, and
revisit earlier versions. You don't need to write code to shape the prototype,
and you can export the React project when you're ready to develop it further.

<p align="center">
  <img src="docs/images/demo.gif" width="900"
       alt="Sped-up demo: a coffee roaster prompt is typed into Describe, Material UI, the Roastery design system and light mode are selected, and the app is built. The generated app is explored, the Inspector is used to ask for the low-stock card to turn amber, and the version diff is shown.">
</p>

**Install on an Apple silicon Mac.** Download the signed DMG from the
[latest release](https://github.com/awslabs/no-code-frontend-builder/releases/latest)
and follow [Install](#install). To run from source instead, follow
[Develop Locally](#develop-locally), or [Package for macOS](#package-for-macos)
to build your own unsigned DMG. A source build downloads public dependencies
the first time. No AWS credentials are needed. Install and sign in to Kiro CLI
separately when you're ready to generate or edit a project.

For a first build, try this in **Describe**: *Build a stockroom desk with
three mock supplies. Show each supply's on-hand count and a Receive delivery
button that adds one unit.* In the preview, click the button for one supply
and check that only its count increases.

The desktop app runs locally and does not collect telemetry. That does not
mean AI features work offline: the app passes prompts and relevant project
content to Kiro CLI for generation, edits, and import analysis.

## Install

The [latest release](https://github.com/awslabs/no-code-frontend-builder/releases/latest)
has a DMG for Apple silicon Macs running macOS 13 or later. There's no Intel
Mac or Windows installer yet.

The app and the disk image are signed with a Developer ID certificate,
notarized by Apple, and stapled.

1. Download the DMG and `SHA256SUMS` from the latest release, then open the DMG.
2. Drag **No-Code Frontend Builder** to **Applications**.
3. Open it from Applications. If macOS asks whether to open an app
   downloaded from the internet, choose **Open**.
4. Install and sign in to [Kiro CLI](https://kiro.dev/docs/getting-started/installation/)
   before your first AI build. You don't need to sign in just to open the
   builder.

To check the download yourself, run these commands in the folder that holds
both files:

```sh
shasum -a 256 -c SHA256SUMS
spctl -a -vv -t open --context context:primary-signature No-Code-Frontend-Builder-*-arm64.dmg
```

`spctl` should report `accepted` and `source=Notarized Developer ID`.

## Features

- Frontend-only React project generation with local mocked data
- Local preview and chat-based edits
- Create, open, rename, duplicate, and delete projects; on macOS, import frontend projects with a `package.json` and a dev or start script. HTML-only folders are not supported.
- Snapshot history, screenshots, architecture documentation, and ZIP export
- Per-project Kiro settings (model, effort, agent, tool trust, reflection)
  with app-level defaults that new projects inherit
- Reusable design systems (brand colors, typography, shape, density, notes)
  applied to builds and chat edits
- Open generated source in Kiro

| | |
|---|---|
| ![In the shipment preview, an inspector comment on the Priority Shipments heading reads "Make shipment status easier to scan."](docs/images/inspector-comment.webp) | ![The design review lists findings, with an Apply fix action next to a finding.](docs/images/review-findings.webp) |
| **Point at what to change.** Click an element in the preview and describe the change. | **Review the design.** Findings come with a one-click Apply fix request. |
| ![The read-only code viewer displays React source from the generated shipment prototype.](docs/images/generated-source.webp) | ![An architecture document describes the generated shipment prototype.](docs/images/architecture-doc.webp) |
| **Read the generated source.** It's a React and TypeScript project you can export. | **Document the architecture.** Generate a component diagram for the prototype. |

## Requirements

- macOS, or Windows with WSL for Kiro CLI
- [Kiro CLI](https://kiro.dev/docs/getting-started/installation/), signed in
  with `kiro-cli login` for generation and chat. On Windows, install and sign
  in inside your default WSL distribution.
- For the installer: an Apple silicon Mac running macOS 13 or later
- For source development: Node.js 24 and Python 3.12 (the versions used in CI)

The desktop app stores generated projects under your Documents folder:

```text
~/Documents/No-Code Frontend Builder/projects/
```

Reopening a project restores its source and version history. Data entered
in a preview may not survive reopening: if the preview starts on a new port,
the browser uses a different `localStorage` for that preview.

## User Guides

- [macOS guide](guides/macos-user-guide.md)
- [Windows guide](guides/windows-user-guide.md)

## Develop Locally

To run the desktop app from a fresh checkout on macOS, run these commands at
the repository root. Electron starts the backend with a per-launch token; the
first launch also builds the renderer and source parser.

```bash
python3.12 -m venv backend/.venv
. backend/.venv/bin/activate
python -m pip install --require-hashes -r backend/requirements.txt
npm ci --prefix desktop
npm start --prefix desktop
```

### Browser Development

To work on the renderer with live reload instead, use two terminals starting
at the repository root. In the first, start the local API:

```bash
cd backend
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install --require-hashes -r requirements.txt
npm ci --prefix trusted_parser --ignore-scripts
npm run build --prefix trusted_parser
NO_CODE_FRONTEND_BUILDER_ALLOW_UNAUTHENTICATED=1 python app.py
```

The local API fails closed. In the packaged app Electron injects a per-launch
token; when running the backend by hand there is no token, so the
`NO_CODE_FRONTEND_BUILDER_ALLOW_UNAUTHENTICATED=1` opt-in is required or every
`/api/*` request returns 401. Use this mode only on your own machine;
do not expose either server to the network.

In the second terminal, start the renderer:

```bash
cd web-app
npm ci
npm run dev
```

Open `http://localhost:5173`.

## Package for macOS

To build an unsigned DMG on your Mac, start at the repository root and run:

```bash
cd desktop
./build.sh --mac
```

The output DMG is written to `desktop/dist/`.

## Project Layout

```text
backend/       Flask API for local project management and Kiro CLI operations
web-app/       React renderer
desktop/       Electron shell and package build
template/      Neutral frontend-only starter project
prompt/        Kiro generation prompts
```

## FAQ

**How long does a build take?**
A first build usually takes about 15 to 45 minutes, but it varies a lot. It
depends on how long and detailed the prompt is, the model and effort level in
the project's Kiro settings, and whether reflection is on. Chat edits to an
existing prototype are usually much quicker than the first build.

## Contributing

Report bugs and suggest features in
[GitHub Issues](https://github.com/awslabs/no-code-frontend-builder/issues).
To propose a change, see the [contribution guide](CONTRIBUTING.md) for setup,
tests, and the pull request workflow. The [Code of Conduct](CODE_OF_CONDUCT.md)
applies to project discussions and contributions.

## Security

Use synthetic data for prototypes. Keep secrets and sensitive data out of
prompts, project files, and reference images.

The application runs a local backend, starts local development servers for
previews, and invokes an installed Kiro CLI for generation workflows.
Generated projects run in a local development preview and must be treated as
untrusted code.

In **Default settings**, you can opt in to the **V3** engine for the first
generation pass of new projects whenever the native CLI advertises
`--agent-engine v3`. Your global hooks and default agent do not disable the
option. V3 uses the builder's own files-only agent for that pass; it does
not modify your CLI configuration. Reflection, chat edits, Ask, and import
still require V2 and use their usual settings. Windows/WSL continues to
use V2. Existing projects are not changed.

Builds and previews are not sandboxed. With the default tool setting, Kiro
runs shell commands without asking, with your user account's access, and those
commands are not limited to the project folder. npm, the preview's
development server and the project's own scripts also run with your account's
access. The app gives Kiro a project agent whose settings keep Kiro's file
tools inside the project folder, but on Kiro CLI 3.x that limit may not hold,
because the default tool setting passes `--trust-tools` (see
[Kiro CLI compatibility](SECURITY.md#kiro-cli-compatibility)). None of this is
an operating-system sandbox.

Import only projects you trust: import analysis sends project content to
Kiro, and installs, previews and Kiro's commands then run with your user
account's access.

### Reporting Security Issues

Report suspected vulnerabilities privately using the [security policy](SECURITY.md).
Do not open a public issue or pull request with vulnerability details.

## License

No-Code Frontend Builder is licensed under the [Apache License 2.0](LICENSE).
See [NOTICE](NOTICE) and [third-party licenses](THIRD_PARTY_LICENSES.md) for
attributions and the terms that apply to bundled dependencies.
