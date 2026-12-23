# Changelog

## [4.0.9] - 2026-12-13

### Security

- The app's interface uses es-toolkit 1.54.0, updated from 1.52.0, which fixes
  GHSA-mc5p-3gj7-h877 (high) in its `compat` template function. es-toolkit
  comes in through the Mermaid diagram library.
- New projects use semver 6.3.2 from the generated-app template, updated from
  6.3.1, which fixes the regular expression denial of service advisory
  GHSA-rfgr-cjwv-66j6. semver is a development tool in new projects; to update
  a project created by an earlier version, run `npm update semver` in its
  folder. The web app's development tools also use semver 6.3.2, and the
  desktop build tools use semver 7.8.6. Neither is part of the installed app.
- The npm included with the bundled Node.js 22.23.5 (npm 10.9.9) still
  includes semver 7.7.4, which the advisory covers: no npm release bundles a
  fixed semver yet. electron-builder's own copy of semver 7.7.4, in the desktop
  build tools, also remains.

### Changed

- The app's interface uses React 19.3.1, updated from 19.2.3, along with
  newer releases of DOMPurify (3.5.1), tailwind-merge (3.7.3), fflate (0.8.4)
  and the Radix dialog, select, slot and tooltip components.
- New projects use React 19.3.1, updated from 19.2.8, and react-router-dom
  7.18.7, updated from 7.18.5, from the generated-app template. Projects
  created by earlier versions keep their own lockfile; to update one, run
  `npm install --save-exact react@19.3.1 react-dom@19.3.1 react-router-dom@7.18.7`
  in its folder.
- Dependabot now checks monthly and proposes only major updates, one pull
  request each. Minor and patch updates are taken in occasional bulk updates
  like this one. Security updates are not affected.
- Development tools, which are not part of the installed app: Playwright
  1.66.0, axe-core 4.14.1 in the web app's tests, typescript-eslint 8.76.0,
  eslint-plugin-react-refresh 0.5.8, tw-animate-css 1.5.0 and, in the
  backend, ruff 0.17.7.
- The README has a new FAQ section, starting with how long a build takes and
  what affects it.

## [4.0.8] - 2026-12-07

### Security

- Previews of imported projects identified as Create React App listen only
  on your computer (127.0.0.1). Before, react-scripts listened on every
  network interface, so other devices on your network could reach the
  preview while it ran.
- The backend's development tools use filelock 4.3.0, which fixes the
  advisories published for filelock 4.2.1. filelock is used only by the
  dependency audit tool and isn't part of the app.

### Fixed

- An imported Vite, Next.js or Create React App project's preview starts on
  the port the app assigns to it, whatever the import analysis said about
  passing the port. Before, a Vite project whose analysis gave no port
  option started on Vite's default port while the app waited on another
  one, and the preview failed with "The preview server did not accept
  connections within 30 seconds." Such projects imported with 4.0.7 are
  fixed the next time their preview starts.
- When an imported project's preview fails to start (not when it restarts
  after a chat change), the app log now has the preview server's last
  output. If the server is running but never answers on its port, the log
  on macOS and Linux also names the ports it is listening on.
- After a chat change, an imported project's preview restarts with the
  project's own command, folder and port option, and runs the project's own
  install commands. A clean install such as `npm ci`, which deletes the
  installed dependencies first, runs only where none are installed. Before,
  every project restarted as a Vite project in its root folder, with
  `npm install` and `npm run dev`, so the preview of a Next.js, Create React
  App or subfolder project didn't come back, and a pnpm, Yarn or Bun project
  got an npm install.
- Choosing a folder the app can't read for import says "The app can't read
  this folder. Check its permissions, then choose it again." Before, the
  analysis failed with "Project analysis failed (HTTP 500)".
- The import analysis is now told the names, not the contents, of up to 200
  data, image, font and media files it isn't given, so it shouldn't warn
  that one of them is missing. It still reads only manifests and source
  files. A file is listed only if its name and the folder names above it
  start with an ASCII letter or digit and use only ASCII letters, digits,
  spaces and `. _ @ + -`, and its name doesn't contain "key", "token",
  "secret" or a similar word, even inside a longer word (so `keyboard.svg`
  isn't listed).
- On macOS and Linux, if the folder a preview server or Kiro is started in
  is missing or can't be opened when the program starts (for example, an
  imported project's start folder was removed), the message now ends "the
  project folder was not found." or "the project folder could not be opened
  (permission denied)." instead of naming the folder as if it were a
  program.
- On Windows, if starting Kiro itself fails because WSL is missing, the
  message names WSL: "Kiro could not be started: WSL was not found. Install
  WSL, then try again." (Chat and build requests check for Kiro first and
  still say "Kiro CLI was not found".)
- A version stays restorable if the app stops unexpectedly, for example
  because it crashes or is force-quit, while the generated documentation or
  TRANSCRIPT.md is being added to it. Before, restoring that version failed
  with "Rewind failed. Check file permissions, links, and free disk space.
  Any recovery snapshot remains in history." (the app log said "Snapshot is
  incomplete or has changed"). The app now finishes recording the files the
  next time the project is opened, or the version is restored or updated.
- The Windows guide gives the app log's location as
  `%USERPROFILE%\no-code-frontend-builder-build.log`, as the app's messages
  do.

## [4.0.7] - 2026-12-05

### Security

- When a chat change or an Ask fails unexpectedly, the chat shows a fixed
  message that says where the app log is, instead of the exception's text,
  which could name local file paths. The chat history, and TRANSCRIPT.md once
  a handoff has created it, record the same message. A full disk, a
  permission problem or a read-only project folder is still named.
- The same change applies when duplicating or importing a project fails, and
  when a build's details can't be recorded after its first version is saved.
  These messages also still name a full disk, a permission problem or a
  read-only folder, and an import still explains a folder that can't be
  linked or that changed while it was being linked. When exporting a ZIP
  fails, the message is always the fixed one, because the archive is built
  in memory.
- On Windows, messages that say where the app log is name it as
  `%USERPROFILE%\no-code-frontend-builder-build.log`. Before, they gave the
  full path, which includes your user name. The chat history and
  TRANSCRIPT.md now record such messages.
- When the app can't start a program it runs, the message no longer includes
  the exception's text. This covers a project's preview server, npm when a
  version's preview is started, and kiro-cli. If the program is missing or
  can't be run, the message names it without its folder, for example "pnpm
  was not found" or "Kiro could not be started: kiro-cli could not be run
  (permission denied)". Other start failures get a fixed message.
- When a version's preview can't be started, the message no longer includes
  the preview server's output, which usually names folders on your computer,
  or the exception's text. The server's output is in the app log.
- In the Data panel, a data file that can't be read no longer shows the
  exception's text. A file that isn't valid JSON still shows the line and
  column of the problem.
- When npm install runs but fails, the message no longer ends with npm's last
  line of output, which is usually the path of npm's debug log in your home
  folder. When npm reports an error code, the message names it instead, for
  example "npm install failed with exit code 1 (npm error ENOTFOUND)." The
  start and end of npm's output are in the app log.
- The app bundles Node.js 22.23.5, updated from 22.22.2, which includes the
  Node.js 22 security releases published since 22.22.2. Its npm is 10.9.9
  (from 10.9.7), which bundles tar 7.5.22 (from 7.5.11). Advisories for tar
  that are fixed only in tar 7.5.24 or tar 8 still apply: no npm release
  bundles either yet.

### Fixed

- The Versions list marks a new version as current as soon as a chat change
  saves it. If you opened Versions while the change was running, the list
  kept the previous version marked current until you switched tabs. Saving
  demo data in the Data panel now refreshes the list too when Versions isn't
  open, so Export deck lists the new version. If a refresh fails, the list
  keeps what it showed instead of going empty.
- The project documentation that is generated after a build no longer changes
  a version you have already seen. When the documentation finishes after a
  version is saved and nothing else has changed since, it is added to that
  version, which keeps its time and its place in the list. Before, that
  version was saved again under a new time. Updates to TRANSCRIPT.md after a
  chat message, an Ask or a rewind are recorded the same way.
- The Data panel lists your data files when one of them isn't UTF-8 text or
  is nested too deeply to read. Before, one such file made the panel show no
  data files at all. It is now listed as invalid JSON, and the other files
  are listed as usual.

## [4.0.6] - 2026-12-04

### Changed

- New projects use axe-core 4.14.1 from the generated-app template, updated
  from 4.13.0. axe-core runs the accessibility score in the preview. Projects
  created by earlier versions keep their own lockfile; to update one, run
  `npm install --save-dev --save-exact axe-core@4.14.1` in its folder.
- The app's interface is built with Tailwind CSS 4.3.5, updated from 4.1.18.
- Dependabot now opens one pull request per directory for minor and patch
  updates, instead of one per dependency. Major updates still get their own
  pull request.
- Build and development tools, which are not part of the installed app:
  electron-builder 26.18.1, pytest 9.2.0, ruff 0.17.6 and mypy 2.4.1.

## [4.0.5] - 2026-12-04

### Security

- When a build, documentation run, handoff, design critique, import analysis
  or bulk delete fails unexpectedly, the error message no longer includes the
  exception's text, which could name local file paths. That text goes to the
  app log, and the message says where the log is (bulk delete says only
  "Delete failed"). A full disk, a permission problem or a read-only project
  folder is still named in the message. Errors from npm install and the Kiro
  sign-in check also leave out the exception text.
- Exporting a project as a ZIP on Windows no longer includes files under a
  directory junction inside the project, which could point to a folder
  outside it. Symbolic links were already left out.
- Saving a design system no longer writes through a link placed at its
  temporary file name.

### Fixed

- Loading a starter no longer changes its color mode without saying so. A
  starter that reused a saved design system of the same name took that
  system's color mode: with a saved "Roastery" set to light, loading the dark
  Coffee roaster starter switched the build to light. The saved system is
  still used, and the notice now names it and its color mode: "Starter
  loaded. Using your saved Roastery design system (light)."

### Changed

- Starters no longer have a color mode of their own. A starter's color mode
  is its design system's, and a starter without a design system uses the
  default color mode from settings. If a starter's design system can't be
  selected, the notice says so and names the default color mode it uses
  instead. The color mode tag on a starter card is its design system's.
  Starter files that still have a top-level `theme_mode` load as before; the
  field is ignored. You can still change the color mode before you build, and
  the project's settings record the one it was built with.
- The macOS and Windows user guides say that a starter's color mode comes
  from its design system, and what happens when a saved design system with
  the same name uses another color mode.

## [4.0.4] - 2026-12-03

### Security

- DOMPurify, which the app uses to sanitize Mermaid diagrams, is updated from
  3.4.17 to 3.5.0. This fixes GHSA-qm7q-q8h9-jg8q and GHSA-hrxw-jjj6-2g2j.
  Neither the app nor Mermaid turns on the affected SAFE_FOR_TEMPLATES option.

### Fixed

- Loading a starter or selecting a design system no longer changes the
  component library. A starter that reused a saved design system of the same
  name took that system's library: with a saved "Roastery" set to Material UI,
  loading the Coffee roaster starter switched the build from Cloudscape to
  Material UI without saying so. The library is now set only in project and
  app settings and in the composer. A starter still sets its own library when
  you load it.

### Changed

- Design systems no longer include a component library. The editor has no
  library picker, the list no longer shows one, and saving a project as a
  design system does not copy it. Design systems saved by earlier versions
  load unchanged and their files are not rewritten; a library recorded in them
  is ignored. Color mode stays part of a design system.
- The macOS and Windows user guides say that a design system does not choose
  the component library, and how a starter uses a saved design system with
  the same name.

## [4.0.3] - 2026-12-03

### Security

- New projects now use react-router-dom 7.18.5 and react-router 7.18.5 from
  the generated-app template. This fixes GHSA-2rq8-3rm6-2w8f,
  GHSA-qhgm-jj2j-75wj and GHSA-mjj8-rxh9-q8f5. Projects created by earlier
  versions keep their own lockfile; to update one, run
  `npm install react-router-dom@7.18.5` in its folder.
- Build and development tools, which are not part of the installed app:
  - cross-spawn 7.1.2 in the desktop and web app (GHSA-ghv9-86vm-4v8m).
  - tar 8.1.0 in the desktop packaging tools, through an npm override,
    because electron-builder and node-gyp still ask for tar 7. This fixes the
    20 tar advisories reported against 7.5.22.
  - minimatch 11.0.10 in the desktop and web app, through an npm override
    that replaces only the affected 7.0.0 to 11.0.7 copies
    (GHSA-g3hv-75wg-m249, GHSA-c859-jr93-m5j4).

### Changed

- The macOS user guide bundled with the app now points to the signed
  installer in the latest GitHub release, and lists the checks to run on the
  download before opening it.

## [4.0.2] - 2026-12-02

### Changed

- Generating a handoff bundle reports its progress and result in a notice over
  the preview, not in the chat, so the chat no longer looks busy while it runs.
  You could always keep chatting during generation; the notice and the menu
  item's tooltip now say so, and that it takes a few minutes. The desktop app
  also shows a system notification when it finishes.

### Fixed

- The compare button on the current version in version history did nothing.
  It now shows what the current version changed since the version before it.

## [4.0.1] - 2026-12-01

- Default settings now offers V3 for the first build of a new project when
  the installed native Kiro CLI supports it. A custom default agent or global
  hooks no longer hide this option. V2 remains the default; chat edits, Ask,
  reflection and import continue to use V2.

## [4.0.0] - 2026-11-30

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
- Installing Kiro CLI while the app is open no longer needs a relaunch:
  **Check Again** finds the new CLI, and its message keeps "not found" apart
  from "not signed in". The backend still uses the bundled Node.js and npm
  ahead of other copies on `PATH`. The macOS guide now says to open a new
  Terminal window, or update `PATH`, before `kiro-cli login` and
  `kiro-cli whoami`.
- An imported Create React App or Next.js project keeps its own start command
  after a relaunch. Previously it was restarted as a Vite project and its
  preview never came up.
- A preview is reported ready only when the project's own dev server is
  running and accepting connections. A build or edit whose preview does not
  start now shows "Source saved, preview unavailable" with **Retry preview**,
  instead of "Your app is ready". A failed or timed-out `npm install` returns
  an error with a hint instead of a generic server error, and opening a
  project whose dev server prints nothing no longer hangs.
- A new project is kept once its first version is saved. If its preview then
  cannot be launched, its build details cannot be written (shown as a
  warning), its chat history entry cannot be written (recorded in the
  backend log), or the build is cancelled while the preview
  restarts, the source and version history stay and the preview offers
  **Retry preview**. A preview started with **Retry preview** keeps running
  if the build is closed or cancelled afterwards. Previously, a preview that
  failed to launch, or a failed write after the first version, deleted the
  project. A project settings file that is not valid UTF-8 is now treated
  like one that is not valid JSON; previously it deleted a new build after
  its first version and stopped the project list from loading.
- A Vite preview must get the port the app chose for it. A port another
  program already uses is reported, with a retry, instead of showing that
  program as the preview, and a dev server that cannot be launched returns an
  error with a hint instead of a generic server error. A preview of an
  earlier version follows the same rule.
- Reflection's TypeScript check runs the project's own compiler. It no longer
  falls back to `npx`. When the compiler is missing, cannot run, or fails
  without naming a source error, or another check crashes, reflection reports
  "Validation incomplete" with the reason instead of "Validation passed", and
  starts no fix pass for it.
- When port 5050 is already in use, the app says so and leaves the other
  program running. It no longer stops whatever listens on that port at launch
  or quit. On quit it stops only the backend it started and the preview
  servers that backend reported starting, instead of stopping Node.js and npm
  processes whose command line mentions the projects folder. If the backend
  stops unexpectedly, the app stops those preview servers at once and no
  longer sends requests or its local API token to the port. If the app itself
  is force-quit or crashes, on macOS the backend stops the preview servers it
  started before it exits.
- The shadcn/ui components copied into the web app carry the upstream MIT
  copyright and license, and `THIRD_PARTY_LICENSES.md` includes the full MIT
  text. They were previously labelled as Apache-2.0 only.
- Generated project documentation keeps text in Chinese, Japanese, Korean
  and other scripts, and box-drawing characters. The emoji filter previously
  removed most characters outside Latin, Greek and Cyrillic.

### Security

- The project agent limits Kiro's file tools to the project directory
  (verified with Kiro CLI 2.29 to 2.31; on 3.x see `SECURITY.md`), and a shell
  block list refuses `rm` outside the project, `sudo`, `git push` and
  `npm publish`. Shell commands are not limited to the project folder.
- Ask mode, design reviews and import analysis give Kiro only its read, glob
  and grep tools, so Kiro cannot write files or run commands in those runs.
- The desktop renderer authenticates to the local API with a per-launch
  credential; the local API, desktop IPC and preview windows are restricted to
  loopback and the app.
- A project folder can no longer widen its own Kiro tool permissions. The
  tool-trust preset and the selected agent come from the app's own records,
  not from the project's `ncfb/project.json`, and only an explicit choice in
  settings widens them. Imported and duplicated projects start with **Files
  and shell only** and no custom agent. Existing projects also use Files and
  shell only and no custom agent until you choose again in their settings.
- Kiro never runs without the app's project agent: if the agent cannot be
  prepared, the run is refused instead of falling back to your own agent and
  command-line trust. Kiro CLI versions the app cannot run safely are refused,
  and the V2 agent engine is selected when the CLI offers it. Import analysis
  then falls back to the app's own project detection.
- With the experimental **All tools** preset, a project whose own MCP config
  (`.kiro/settings/mcp.json`) is a link or not an ordinary file is refused
  before Kiro starts. The default and read-only agents drop a base agent's
  `useLegacyMcpJson` and `includeMcpJson` settings, so they never ask Kiro to
  load MCP config files.
- Settings, build metadata, design reviews and the project agent are never
  written through a link inside a project, duplicates and copied imports skip
  links instead of following them, and the Vite cache is removed after an
  edit only when it is a real folder inside the project.
- Delete, rename and duplicate are refused while a project's first build is
  running, and a build never writes into a new project created under the same
  name.
- A project's tool-trust preset and agent belong to its folder, not only to
  its name. A folder put in a project's place outside the app, or a linked
  import whose link now points somewhere else, starts with **Files and shell
  only** and no custom agent. So can a project restored from a backup, moved
  to another Mac, or recreated by a sync tool; choose its preset again in its
  settings. Saving a project's settings sends only the values you changed,
  and saving anything other than the preset or agent leaves them as they
  were. A preset or agent you choose applies to the folder whose settings
  you were shown: if another folder is in the project's place by the time
  you save, the save is refused and the dialog shows that folder's settings
  so you can choose for it. If a first build's folder is replaced outside
  the app, the build stops at its next step, including the next validation
  or fix pass and each step of the final preview restart, and does not save
  into, install or start a preview in, delete, or finish as the
  replacement. Files Kiro wrote before that step may remain in it. A first
  build refuses to start, before writing anything, on a file system that
  does not report folder identities.
- In credential-free browser development, the backend accepts only the local
  Vite renderer's origin and the loopback API host.
- On Windows, Kiro CLI is started with `wsl.exe --exec`, so the Linux default
  shell no longer parses the command first, and the project folder and every
  Kiro CLI argument reach the fixed `bash` script as separate arguments.
  Previously a folder name containing `$` or a backtick could be expanded
  before Kiro CLI started. Open in Kiro IDE gives a folder whose path holds a
  character that `cmd.exe` interprets (such as `&`, `%` or a parenthesis) to
  `Kiro.exe` instead of the `kiro.cmd` launcher, and shows a message when
  `Kiro.exe` is not found.
- Import refuses a folder that is, or contains, the app's projects or data
  folder, before anything is written. Such a folder would have put the app's
  own records within the project's reach, and a copy import would have
  copied the projects folder into itself. Import and analysis requests with
  a malformed body now return a 400 error that names the field.
- The preview of an imported Next.js project is started with
  `-H 127.0.0.1`, so `next dev` listens on 127.0.0.1 only. Previously it
  listened on every network interface. A custom server that ignores `-H` is
  not covered, and this is not a guarantee that an imported project cannot
  listen on the network. With an `npm start` or `npm run-script` command, the
  port and host now reach the project's script; npm previously read them as
  its own options, so a Next.js project with only a `start` script did not
  preview.
- The README, `SECURITY.md` and the macOS guide state what builds and previews
  can reach: they are not sandboxed, and Kiro's shell commands, npm, the
  preview server and project scripts run with your account's access. The
  import folder picker, the import dialog and these documents say to import
  only projects you trust. The settings no longer say that Kiro's file tools
  always stay inside the project; on Kiro CLI 3.x they may not.
