# Starters

Curated example briefs shown on the home screen under "Start from an example".
Each starter is a `<id>.json` file plus a hand-drawn `<id>.svg` thumbnail:

| Field | Meaning |
|---|---|
| `id` | Lowercase letters, digits and hyphens; must match the file name |
| `order` | Display order (ascending) |
| `title`, `tagline` | Card text |
| `prompt` | The brief pre-filled into the Describe box (300+ characters; names pages, key components, `data/*.json` sample data and empty states) |
| `component_lib`, `theme_mode` | Pre-selected library and color mode |
| `design_system` | Optional inline design system, created on first use (idempotent by the slug of its `name`) and selected. Its `theme_mode` must match the starter's. It has no `component_lib`: selecting a design system never changes the library |

Selecting a starter only fills the form — nothing builds until the user presses Build.
Starters are packaged with the desktop app like `prompt/`; they are validated by
[`backend/tests/unit/test_starter_service.py`](../backend/tests/unit/test_starter_service.py).
