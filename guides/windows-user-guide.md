# No-Code Frontend Builder for Windows

## Before You Start

No-Code Frontend Builder uses Kiro CLI inside Windows Subsystem for Linux
(WSL). Install WSL from an elevated PowerShell window:

```powershell
wsl --install
```

After restarting, open a WSL terminal and install Kiro CLI:

```bash
curl -fsSL https://cli.kiro.dev/install | bash
```

The WSL terminal you ran the installer in may not find `kiro-cli` yet. Open
a new WSL terminal before you continue. To keep using the same terminal
instead, update its `PATH` first:

```bash
export PATH="$HOME/.local/bin:$PATH"
```

If a new WSL terminal still cannot find `kiro-cli`, add that `export` line to
your `~/.bashrc` and open another terminal.

Then sign in:

```bash
kiro-cli login
```

Verify that the CLI is available:

```bash
kiro-cli whoami
```

The application guides you through WSL setup if no Linux distribution is
available. Kiro CLI is checked only when a build, edit, specification, or
discovery operation requires it.

## Install

This source release does not include a Windows installer. The source
quickstart in the repository README is for macOS. If you already have a
Windows installer:

1. Run the installer.
2. Complete the WSL setup prompts if they appear.
3. Launch No-Code Frontend Builder.

Projects are stored in:

```text
%USERPROFILE%\Documents\No-Code Frontend Builder\projects\
```

## Build and Edit

1. Describe the frontend you want, upload a specification, or use Discovery
   mode to clarify requirements. You can also attach reference images
   (mockups, screenshots, whiteboard photos) to guide the look.
2. Select a component library, an optional design system, and model.
3. Name the project and start the build.
4. Review the local preview and use the chat panel to request changes.

While a build is running you can press Back and choose **Run in background**
to keep it going while you browse or open another project — a pill on the
Home screen tracks it and you can click it any time to jump back in — or
choose **Cancel build** to stop it. Cancelling discards the project unless
its first version is already saved; a saved project stays on Home.

Generated projects are frontend-only. They use mocked data and local browser
storage unless you add your own integrations after export.

## Working With Your Prototype

**Versions.** Every build, edit, and rewind saves a numbered version of the
whole project (v0, v1, …); the current number is shown next to the project
name. Open **Versions** from the ⋯ menu to **Preview** any version in the
preview pane without touching the project (a banner shows which version you
are looking at, with **Back to current** and **Rewind** buttons), compare it
with the current one, or **Rewind** to it. Rewinding never deletes anything:
the old state is copied forward as a new version, so you can always go back
again. Edits that fail are saved too, so a broken change is one click from
undone.

**Point instead of describe.** Three tools in the preview toolbar cut down on
explaining where something is:

- The **inspector** (crosshair) lets you click an element in the preview and
  attach a comment about it to your next message.
- Any screenshot you capture, paste, or upload can be **annotated** with
  arrows, boxes, and labels before you send it. Click the pencil on the
  attachment; the clean original is kept alongside the marked-up copy.
- Crashes in the preview show up as a red **error badge**. Open it and click
  **Fix this** to hand the error to Kiro.

**Edit demo data directly.** Sample data lives in JSON files under `data/`
in the project. **Tools → Data** opens it as an editable table: change names
and numbers, add or remove rows, or round-trip through CSV, and save without
a chat turn. Saving changes the data file and records a version. A preview
that reads previously saved browser data may still show the old values. For
imported projects that hard-code their sample data, the panel offers a
one-click request to move it into `data/`.

**Show it off.** Wrap the preview in a generic phone, tablet, or laptop frame from
the header, then use **Presentation mode** (screen icon, or Ctrl+Shift+P) to go
fullscreen with the builder hidden. Arrow keys step through the app's pages;
Esc returns to the builder without losing your place in the app. To give the
preview the whole window without going fullscreen, hide the chat with the
panel button at the right end of the header; it opens again when something
is sent to it.

**Hand it off.** From the ⋯ menu you can export the source as a ZIP, generate
a **handoff bundle** (`HANDOFF.md`, Kiro steering, and a `TRANSCRIPT.md` of
the whole chat: every Build and Ask message with Kiro's reply and the version
it created, kept up to date after each message), download that transcript, or
**Open in Kiro IDE** to continue development (the button is disabled, with a
link to
https://kiro.dev/, when the IDE is not installed; install it and restart
No-Code Frontend Builder).

**Start from an example.** The home screen offers eight curated starters —
a coffee roaster's operations app, a clinic scheduler, a SaaS analytics
dashboard, and more. Picking one fills in the description and component
library and selects the starter's design system, which sets the color mode. If
you already have a design system with the same name, the starter selects yours
instead and uses its color mode. When that differs from the starter's, a notice
says so, for example "Using your saved Roastery design system (light)." The
component library stays the starter's. Edit anything you like; nothing builds
until you click **Build**.

**Ask before you change.** The composer has a **Build / Ask** switch. In Ask
mode Kiro reads the project with read-only tools and explains it — where a
piece of text lives, why a page looks the way it does, what a change would
involve — without touching a file or saving a version. Every answer has
**Make this change**, which flips back to Build with the answer quoted.

**Change text in place.** With the inspector active, click a heading, label,
or button and choose **Edit text** (or **Edit placeholder** on an input) to
type the new wording directly in the preview. Enter saves, Esc cancels. The
source file is updated without a Kiro run and a version is recorded; rapid
edits to the same file within a minute share one version. Text that comes
from code or data instead offers **Edit in Data** or a chat prefill.

**Capture every page and export a deck.** ⋯ → **Capture all pages** visits
each page of the app in the background and saves a screenshot (errors on
pages you weren't looking at appear in the error badge, tagged with their
route). ⋯ → **Export deck…** turns those captures into a PowerPoint or PDF —
title slide, an optional screen-flow slide for multi-page apps, one slide per page with speaker notes, and
a closing slide — saved under `exports/` in the project. Choose desktop or
phone framing and light or dark slides.

**See how pages connect.** **Tools → Pages** now draws a flow map: one card
per page with its latest screenshot and arrows for every link between them.
Double-click a card to open that page in the preview, or export the map as a
PNG. The compact list view is one click away.

**Read the code.** **Tools → Code** opens a read-only, syntax-highlighted
view of the project's `src/` and `data/` folders (build scaffolding at the
project root is left out). **Reveal** links from the inspector, the error
badge and the Versions diff open the exact file and line. Edits still go
through chat, inline text editing, or **Open in Kiro IDE**.

**Either theme, any device.** The sun/moon button in the header flips the
preview between dark and light without changing the project's theme setting.
New prototypes are built to support both schemes, with the project's colour
mode as the default. If a prototype only has styles for one scheme (for
example one built before this release), a notice appears over the preview
with an "Add dark mode" button that drafts the request for Kiro.
In the **Device** menu, choose **Phone frame**, **Tablet frame**, or **Laptop
frame**. Choose **Full width** to remove the frame and fill the preview pane.

## Settings

Click the gear icon in the header to change how Kiro runs:

- On the home screen it edits the defaults that new projects inherit.
- With a project open it edits that project only. Every build, chat edit,
  specification, and review for the project uses these values.

You can set the model, reasoning effort, kiro-cli agent, which tools Kiro may
run without confirmation, and whether generated code is validated and
auto-fixed. The component library, color mode, and brand colors a project was
built with are stored alongside them. In chat mode a compact model and effort
switcher sits under the message box.

Settings are stored locally: app defaults next to your projects folder and
project settings in `<project>/ncfb/project.json`. Your own kiro-cli
configuration is never modified; the app passes these choices as command-line
options for each run.

The tool permissions and the kiro-cli agent are the exception: the app keeps
them in its own data folder, next to the app defaults, and ignores the copy in
`project.json`, so a project folder cannot grant itself wider permissions. An
imported or duplicated project, or one created before this release, uses
**Files and shell only** and no custom agent until you choose otherwise in its
settings.

You can also create **design systems** from the build screen: reusable sets of
brand colors, color mode, typography, shape, density, and style notes. Apply
one to a build and its look carries through the initial generation and later
chat edits, or save an existing project's look as a new system to reuse it.

Selecting a design system sets the color mode for the build along with its
brand colors. You can still switch between light and dark in the component
library preview before you build. Without a design system, a build starts from
the color mode in settings.

A design system does not include a component library. Choose the library in
the composer or in settings; selecting a design system leaves it unchanged.
Design systems saved by an earlier version may still record a library; it is
ignored.

## Kiro CLI Troubleshooting

### The app says you are not signed in, but you are

The app checks your sign-in by running `kiro-cli whoami` inside your
**default** WSL distribution. If that command fails or times out there, the
app reports that you are signed out, even if `kiro-cli` works in another
terminal.

1. Check which distribution is the default (marked with `*`):

   ```powershell
   wsl -l -v
   ```

   If you installed or signed in to Kiro CLI in a different distribution,
   either make that one the default (`wsl --set-default <Name>`) or install
   and sign in to Kiro CLI in the default one.

2. Open a terminal in the default distribution (run `wsl` from PowerShell)
   and confirm the sign-in:

   ```bash
   kiro-cli whoami
   ```

   If this fails, your session has expired. Run `kiro-cli login` and try the
   build again. Kiro CLI installed on the Windows side (outside WSL) is not
   used by the app.

3. If `whoami` succeeds in WSL, check where the CLI is installed:

   ```bash
   which kiro-cli
   ```

   The app looks for it on the login-shell `PATH` of the default
   distribution, then in `~/.local/bin` and `~/.kiro/bin`. For any other
   location, set the WSL-side path as described below.

4. Exit the app completely and launch it again. The app keeps the
   `kiro-cli` it found at startup, so a moved copy or a changed
   `NO_CODE_FRONTEND_BUILDER_KIRO_BIN` takes effect only after a relaunch.
   (If the app started before Kiro CLI was installed, it finds a new install
   in those places the next time you click **Check Again** or start a
   build.) The first WSL start after a reboot can take 20 to 30 seconds; if
   the sign-in check times out during that window, wait a moment and retry
   the build.

5. If it still reports you as signed out, look at the end of the log file
   (see the Logs section below). Lines tagged `[KIRO]` show which
   `kiro-cli` the app used and what `whoami` returned.

### The app cannot find Kiro CLI

Run this inside WSL to locate the CLI:

```bash
which kiro-cli
```

For a nonstandard installation, set the WSL-side absolute path as the Windows
user environment variable `NO_CODE_FRONTEND_BUILDER_KIRO_BIN`, then restart
the application.

## Logs

```text
C:\Users\<username>\no-code-frontend-builder-build.log
```

## Security Notice

Review, test, and secure generated code before production use. Do not include
secrets or sensitive data in prompts or generated projects without an
independent security assessment.

The application starts a local backend for the desktop interface and protects
packaged API requests with a per-launch credential. Generated projects run in a
local development preview and must be treated as untrusted code. See the
Security section of the project README for the reporting process.

Builds and previews are not sandboxed. With the default tool setting, Kiro
runs shell commands inside WSL without asking, with your Linux account's
access, and those commands are not limited to the project folder. By default
WSL can also read and change your Windows files (for example under `/mnt/c`)
and start Windows programs, so those commands can reach your Windows files
too. npm, the preview's development server and the project's own scripts run
on Windows with your Windows account's access. The app gives Kiro a project
agent whose settings keep Kiro's file tools inside the project folder, but on
Kiro CLI 3.x that limit may not hold, because the default tool setting passes
`--trust-tools` (see Kiro CLI Compatibility in the project's SECURITY.md).
None of this is an operating-system sandbox.
