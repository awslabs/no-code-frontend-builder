# Starters

Curated example briefs shown on the home screen under "Start from an example".
Each starter is a `<id>.json` file plus a hand-drawn `<id>.svg` thumbnail:

| Field | Meaning |
|---|---|
| `id` | Lowercase letters, digits and hyphens; must match the file name |
| `order` | Display order (ascending) |
| `title`, `tagline` | Card text |
| `prompt` | The brief pre-filled into the Describe box (300+ characters; names pages, key components, `data/*.json` sample data and empty states) |
| `component_lib` | Pre-selected library |
| `design_system` | Optional inline design system, created on first use (idempotent by the slug of its `name`) and selected. Its `theme_mode` is the starter's color mode, together with its brand colors. It has no `component_lib`: selecting a design system never changes the library |

A starter has no color mode of its own. Its design system sets it, and a starter
without one uses the app default. If the user already has a design system with
the same name, the starter selects that one, with its own color mode; when the
mode differs from the starter's, the notice names the saved system and its mode.
The gallery's color mode tag is the starter's design system's.

Files written for an earlier version may still have a top-level `theme_mode`, or a
`component_lib` inside `design_system`. Both are ignored, so those files still load.

Selecting a starter only fills the form — nothing builds until the user presses Build.
Starters are packaged with the desktop app like `prompt/`; they are validated by
[`backend/tests/unit/test_starter_service.py`](../backend/tests/unit/test_starter_service.py).
