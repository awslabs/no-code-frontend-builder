#!/bin/bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

set -euo pipefail

echo "🚀 Building No-Code Frontend Builder Electron App"
echo "================================="

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT_DIR="$(dirname "$SCRIPT_DIR")"
PARSER_DIR="$ROOT_DIR/backend/trusted_parser"

# Single source of truth for the packaged directory list and the bundled
# runtime versions/URLs/checksums, shared with build-win.ps1. Keeping both
# scripts on one manifest prevents the drift that previously stripped data/
# from packaged apps and required starters/ to be added to each script
# separately.
MANIFEST_FILE="$SCRIPT_DIR/packaging-manifest.json"

manifest_get() {
    # Print a string value or a newline-separated list from the packaging
    # manifest. Any problem (python3 missing, manifest absent or malformed,
    # key missing or empty) is a hard failure: the checksum values read here
    # are a supply-chain control and must never be silently skipped.
    local query=$1
    if ! command -v python3 >/dev/null 2>&1; then
        echo "❌ python3 is required to read $MANIFEST_FILE" >&2
        exit 1
    fi
    python3 - "$MANIFEST_FILE" "$query" <<'PYEOF'
import json
import sys

path, query = sys.argv[1], sys.argv[2]
try:
    with open(path, "r", encoding="utf-8") as handle:
        data = json.load(handle)
except (OSError, ValueError) as exc:
    sys.exit(f"❌ packaging manifest {path} is missing or malformed: {exc}")
node = data
for key in query.split("."):
    if not isinstance(node, dict) or key not in node:
        sys.exit(f"❌ packaging manifest {path} is missing required key: {query}")
    node = node[key]
if isinstance(node, list):
    if not node or not all(isinstance(item, str) and item for item in node):
        sys.exit(f"❌ packaging manifest key {query} must be a non-empty list of strings")
    print("\n".join(node))
elif isinstance(node, str) and node:
    print(node)
else:
    sys.exit(f"❌ packaging manifest key {query} must be a non-empty string")
PYEOF
}

cd "$SCRIPT_DIR"

# Parse arguments
TARGET="mac"  # default
USAGE="Usage: ./build.sh${ENV_USAGE:-} [--mac|--win|--all]${SIGN_USAGE:-}"
while [[ $# -gt 0 ]]; do
    case $1 in
        --win|--windows)
            TARGET="win"
            shift
            ;;
        --mac|--macos)
            TARGET="mac"
            shift
            ;;
        --all)
            TARGET="all"
            shift
            ;;
        *)
            echo "Unknown option: $1"
            echo "$USAGE"
            exit 1
            ;;
    esac
done

# Detect architecture
ARCH=$(uname -m)
echo "Host architecture: $ARCH"
echo "Build target: $TARGET"

# Step 1: Install Electron dependencies
echo ""
echo "📦 Installing Electron dependencies..."
npm ci

# Steps 2-5: build the trusted parser and web app, then stage web-app/,
# backend/, template/, prompt/, starters/ and legal/ into desktop/. One
# script does this for builds and for `npm start`; the copies are not
# committed.
echo ""
"$SCRIPT_DIR/scripts/stage.sh"
cd "$SCRIPT_DIR"

# Step 6: Download standalone Python (platform-specific)
echo ""
echo "🐍 Setting up standalone Python..."
PYTHON_DIR="$SCRIPT_DIR/python-standalone"
rm -rf "$PYTHON_DIR"
mkdir -p "$PYTHON_DIR"

download_python() {
    local platform=$1
    local python_url=""
    local python_sha256=""
    local archive=""

    case $platform in
        mac-arm64|mac-x64|win-x64)
            ;;
        *)
            echo "❌ Unsupported Python platform: $platform"
            exit 1
            ;;
    esac

    python_url="$(manifest_get "runtimes.python.platforms.$platform.url")"
    python_sha256="$(manifest_get "runtimes.python.platforms.$platform.sha256")"

    echo "   Downloading Python for $platform..."
    archive="$(mktemp "${TMPDIR:-/tmp}/no-code-frontend-builder-python.XXXXXX")"
    download_and_verify "$python_url" "$python_sha256" "$archive"
    tar xzf "$archive" -C "$PYTHON_DIR" --strip-components=1
    rm -f "$archive"
}

install_python_deps() {
    local pip_path=$1
    local site_packages
    site_packages="$(dirname "$pip_path")/../lib/python3.12/site-packages"
    echo "   Installing Python dependencies..."
    "$pip_path" install \
        --isolated \
        --index-url https://pypi.org/simple \
        --require-hashes \
        --no-deps \
        --target="$site_packages" \
        -r "$ROOT_DIR/backend/requirements.txt" \
        --quiet
}

# Step 7: Download standalone Node.js (platform-specific)
echo ""
echo "📦 Setting up standalone Node.js..."
NODE_DIR="$SCRIPT_DIR/node-standalone"
rm -rf "$NODE_DIR"
mkdir -p "$NODE_DIR"

download_node() {
    local platform=$1
    local node_url=""
    local node_sha256=""
    local node_version=""
    local archive=""
    local extract_dir=""

    case $platform in
        mac-arm64|mac-x64|win-x64)
            ;;
        *)
            echo "❌ Unsupported Node.js platform: $platform"
            exit 1
            ;;
    esac

    node_url="$(manifest_get "runtimes.node.platforms.$platform.url")"
    node_sha256="$(manifest_get "runtimes.node.platforms.$platform.sha256")"
    node_version="$(manifest_get "runtimes.node.version")"

    echo "   Downloading Node.js for $platform..."
    if [[ "$platform" == "win-x64" ]]; then
        extract_dir="$(mktemp -d "${TMPDIR:-/tmp}/no-code-frontend-builder-node.XXXXXX")"
        archive="$extract_dir/node.zip"
        download_and_verify "$node_url" "$node_sha256" "$archive"
        unzip -q "$archive" -d "$extract_dir"
        mv "$extract_dir/node-v$node_version-win-x64/"* "$NODE_DIR/"
        rm -rf "$extract_dir"
    else
        archive="$(mktemp "${TMPDIR:-/tmp}/no-code-frontend-builder-node.XXXXXX")"
        download_and_verify "$node_url" "$node_sha256" "$archive"
        tar xzf "$archive" -C "$NODE_DIR" --strip-components=1
        rm -f "$archive"
    fi
}

download_and_verify() {
    local url=$1
    local expected_sha256=$2
    local output_path=$3
    local actual_sha256=""

    curl --fail --location --retry 3 --output "$output_path" "$url"
    actual_sha256="$(shasum -a 256 "$output_path" | awk '{print $1}')"
    if [[ "$actual_sha256" != "$expected_sha256" ]]; then
        echo "❌ SHA-256 mismatch for $(basename "$output_path")"
        echo "   Expected: $expected_sha256"
        echo "   Actual:   $actual_sha256"
        rm -f "$output_path"
        exit 1
    fi
}

# Build based on target
cd "$SCRIPT_DIR"

if [[ "$TARGET" == "mac" ]] || [[ "$TARGET" == "all" ]]; then
    echo ""
    echo "🍎 Building for macOS..."
    
    # Download macOS runtimes
    if [ "$ARCH" = "arm64" ]; then
        download_python "mac-arm64"
        download_node "mac-arm64"
    else
        download_python "mac-x64"
        download_node "mac-x64"
    fi
    install_python_deps "$PYTHON_DIR/bin/pip3"
    
    # Remove __pycache__ directories from the Python bundle.
    # These .pyc files add thousands of files to the app bundle, dramatically
    # slowing down code signing and potentially causing notarization issues.
    # Python regenerates them automatically on first import at runtime.
    echo "   Cleaning __pycache__ from Python bundle..."
    find "$PYTHON_DIR" -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
    PYCACHE_COUNT=$(find "$PYTHON_DIR" -type d -name "__pycache__" 2>/dev/null | wc -l | tr -d ' ')
    echo "   ✅ Python cache cleaned (remaining: $PYCACHE_COUNT)"
    
    echo ""
    echo "🔨 Building Electron app for macOS..."
    # Disable automatic certificate discovery so unsigned builds skip signing entirely.
    export CSC_IDENTITY_AUTO_DISCOVERY=false
    npm run build:mac

fi

if [[ "$TARGET" == "win" ]] || [[ "$TARGET" == "all" ]]; then
    echo ""
    echo "🪟 Building for Windows..."
    
    # Download Windows runtimes
    rm -rf "$PYTHON_DIR" "$NODE_DIR"
    mkdir -p "$PYTHON_DIR" "$NODE_DIR"
    
    download_python "win-x64"
    download_node "win-x64"
    
    # Cross-download CPython 3.12 Windows wheels from the reviewed hash lock.
    echo "   Installing Python dependencies for Windows..."
    TEMP_WHEELS=$(mktemp -d)
    
    python3 -m pip download \
        --isolated \
        --index-url https://pypi.org/simple \
        --require-hashes \
        --no-deps \
        --only-binary=:all: \
        --platform win_amd64 \
        --implementation cp \
        --python-version 312 \
        --abi cp312 \
        -r "$ROOT_DIR/backend/requirements.txt" \
        -d "$TEMP_WHEELS" \
        --quiet
    
    # Extract wheels to site-packages
    WIN_SITE_PACKAGES="$PYTHON_DIR/Lib/site-packages"
    mkdir -p "$WIN_SITE_PACKAGES"
    
    shopt -s nullglob
    wheels=("$TEMP_WHEELS"/*.whl)
    if [[ ${#wheels[@]} -eq 0 ]]; then
        echo "❌ No Windows wheels were downloaded"
        exit 1
    fi
    echo "   Downloaded ${#wheels[@]} wheel files"

    for wheel in "${wheels[@]}"; do
        echo "   Extracting: $(basename "$wheel")"
        unzip -q -o "$wheel" -d "$WIN_SITE_PACKAGES"
    done
    shopt -u nullglob
    rm -rf "$TEMP_WHEELS"
    echo "   Windows dependencies installed to $WIN_SITE_PACKAGES"
    
    # Remove __pycache__ directories from the Windows Python bundle.
    # Same rationale as macOS: fewer files = faster builds, avoids notarization-like issues.
    echo "   Cleaning __pycache__ from Python bundle..."
    find "$PYTHON_DIR" -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
    
    echo ""
    echo "🔨 Building Electron app for Windows..."
    npm run build:win
fi

echo ""
echo "✅ Build complete!"
echo ""
echo "📍 Output: $SCRIPT_DIR/dist/"
echo ""

if [[ "$TARGET" == "mac" ]] || [[ "$TARGET" == "all" ]]; then
    echo "macOS:"
    ls -lh "$SCRIPT_DIR/dist/"*.dmg 2>/dev/null || echo "   (no .dmg found)"
fi

if [[ "$TARGET" == "win" ]] || [[ "$TARGET" == "all" ]]; then
    echo "Windows:"
    ls -lh "$SCRIPT_DIR/dist/"*.exe 2>/dev/null || echo "   (no .exe found)"
fi

echo ""
if [[ "$TARGET" == "win" ]] || [[ "$TARGET" == "all" ]]; then
    echo "📋 Windows requirements:"
    echo "   • Windows Subsystem for Linux (WSL) must be installed"
    echo "   • kiro-cli must be installed inside WSL"
fi
