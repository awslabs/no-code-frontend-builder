# Changelog

## [4.0.0] - Unreleased

Initial public release.

### Added

- Describe an app in plain language and Kiro CLI builds a frontend-only React
  prototype with local mocked data. Freeflow, specification and discovery
  build modes, with reflection and code validation passes.
- Live local preview with chat-based edits; an Ask mode for read-only
  questions; an element inspector that sends comments on the elements you
  click and edits plain text in place; and runtime error capture with
  one-click fix requests.
- Linear version history: every build, edit and rewind is a numbered version
  you can preview, diff against the current source, or rewind to.
- Per-project Kiro CLI settings (model, effort, agent, tool-trust preset,
  reflection) with app-level defaults, and reusable design systems applied to
  builds and chat edits.
- Preview tools: device frames, presentation mode, a dark/light toggle,
  navigation and screen-flow maps, a live axe-core accessibility score, a demo
  data editor, a read-only code view and component isolation.
- Screenshots with annotation, capture of every page, and PowerPoint or PDF
  deck export.
- Project create, open, rename, duplicate, import and delete; architecture
  documentation; a handoff bundle (`HANDOFF.md`, a Kiro steering file and a
  chat transcript); ZIP export; and Open in Kiro IDE.
- A starter gallery of example briefs and reference images to guide a build.
- Eight ready-made design systems, one for each starter, covering every
  supported component library in light and dark.

### Fixed

- Quitting on macOS no longer mistakes the app's own backend connection for an orphaned server and terminates the app before shutdown finishes.
- Export Screenshots now counts captures saved by PowerPoint and PDF exports.
  Previously, the menu and export message could show fewer files than the ZIP contained.
- Exported screen-flow diagrams keep return arrows and their labels within the image.
- Windows packages retain npm and its dependencies from the bundled Node.js
  runtime. The packaging tool previously omitted the runtime's top-level
  `node_modules` directory, leaving npm's launchers without their code.

### Security

- Kiro's file tools are confined to the project directory, and a shell block
  list refuses `rm` outside the project, `sudo`, `git push` and `npm publish`.
- Ask mode, design reviews and import analysis give Kiro only its read, glob
  and grep tools, so Kiro cannot write files or run commands in those runs.
- The desktop renderer authenticates to the local API with a per-launch
  credential; the local API, desktop IPC and preview windows are restricted to
  loopback and the app.
