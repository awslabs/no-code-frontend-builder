#!/bin/bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Stage the app's resources into desktop/ from their authoritative sources:
# web-app/ (built), backend/, template/, prompt/, starters/ and the legal
# notices. These copies are build output and are not committed (see
# .gitignore); build.sh runs this before packaging, and `npm start` runs it
# for source development.
#
#   scripts/stage.sh                 build web-app and the trusted parser, then copy
#   scripts/stage.sh --reuse-builds  reuse existing builds when present (npm start)

set -euo pipefail

DESKTOP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
ROOT_DIR="$(dirname "$DESKTOP_DIR")"
PARSER_DIR="$ROOT_DIR/backend/trusted_parser"
MANIFEST_FILE="$DESKTOP_DIR/packaging-manifest.json"

BUILD=1
if [[ "${1:-}" == "--reuse-builds" ]]; then
    # A fresh clone has no builds yet; build them once rather than fail.
    if [[ -f "$ROOT_DIR/web-app/dist/index.html" && -f "$PARSER_DIR/dist/runner.cjs" ]]; then
        BUILD=0
    fi
elif [[ -n "${1:-}" ]]; then
    echo "Usage: scripts/stage.sh [--reuse-builds]" >&2
    exit 2
fi

manifest_list() {
    python3 - "$MANIFEST_FILE" "$1" <<'PYEOF'
import json, sys
path, key = sys.argv[1], sys.argv[2]
try:
    with open(path, encoding="utf-8") as handle:
        value = json.load(handle)[key]
except (OSError, ValueError, KeyError) as exc:
    sys.exit(f"❌ packaging manifest {path}: cannot read {key}: {exc}")
if not isinstance(value, list) or not value or not all(isinstance(v, str) and v for v in value):
    sys.exit(f"❌ packaging manifest key {key} must be a non-empty list of strings")
print("\n".join(value))
PYEOF
}

if [[ $BUILD -eq 1 ]]; then
    # Run npm from inside each package rather than with --prefix: under
    # `npm run stage` npm exports npm_config_* (including the desktop
    # prefix) into this script, and --prefix then resolves against
    # desktop/package-lock.json.
    echo "Building trusted source parser..."
    (cd "$PARSER_DIR" && env -u npm_config_prefix npm ci --ignore-scripts && env -u npm_config_prefix npm run build)

    echo "⚛️  Building React frontend..."
    (cd "$ROOT_DIR/web-app" && env -u npm_config_prefix npm ci && env -u npm_config_prefix npm run build)
fi

for required in "$ROOT_DIR/web-app/dist/index.html" "$PARSER_DIR/dist/runner.cjs"; do
    if [[ ! -f "$required" ]]; then
        echo "❌ $required is missing after the build" >&2
        exit 1
    fi
done

echo "📁 Staging web app..."
rm -rf "$DESKTOP_DIR/web-app"
mkdir -p "$DESKTOP_DIR/web-app"
cp -r "$ROOT_DIR/web-app/dist/"* "$DESKTOP_DIR/web-app/"

echo "🐍 Staging backend..."
rm -rf "$DESKTOP_DIR/backend"
mkdir -p "$DESKTOP_DIR/backend/code_validator"
cp "$ROOT_DIR/backend/"*.py "$DESKTOP_DIR/backend/"
cp "$ROOT_DIR/backend/code_validator/"*.py "$DESKTOP_DIR/backend/code_validator/"
# The test suite is not shipped (pytest is not bundled). Prune after copying
# so a new exclusion only has to be added to the manifest.
while IFS= read -r exclude_glob; do
    find "$DESKTOP_DIR/backend" -type f -name "$exclude_glob" -delete
done <<< "$(manifest_list backend_exclude_globs)"
cp "$ROOT_DIR/backend/requirements.in" "$ROOT_DIR/backend/requirements.txt" "$DESKTOP_DIR/backend/"
mkdir -p "$DESKTOP_DIR/backend/trusted_parser/dist"
cp "$PARSER_DIR/dist/runner.cjs" "$PARSER_DIR/dist/babel-parser.cjs" \
    "$PARSER_DIR/dist/babel-parser.LICENSE" "$DESKTOP_DIR/backend/trusted_parser/dist/"

echo "📋 Staging template, prompts, and starters..."
while IFS= read -r packaged_dir; do
    rm -rf "${DESKTOP_DIR:?}/$packaged_dir"
    cp -r "$ROOT_DIR/$packaged_dir" "$DESKTOP_DIR/"
done <<< "$(manifest_list copied_dirs)"
# node_modules and dist/ in the template are local build leftovers; generated
# projects never use them.
find "$DESKTOP_DIR/template" \( -name node_modules -o -name dist \) -type d -prune -exec rm -rf {} + 2>/dev/null || true

echo "📄 Staging license notices..."
rm -rf "$DESKTOP_DIR/legal"
mkdir -p "$DESKTOP_DIR/legal"
while IFS= read -r legal_file; do
    cp "$ROOT_DIR/$legal_file" "$DESKTOP_DIR/legal/"
done <<< "$(manifest_list legal_files)"

echo "✓ Staged into $DESKTOP_DIR"
