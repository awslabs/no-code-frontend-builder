#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
BACKEND_DIR="$(dirname "$(dirname "$SCRIPT_DIR")")"
VENV_DIR="$SCRIPT_DIR/.test-venv"

cleanup() {
    echo "Cleaning up test venv..."
    rm -rf "$VENV_DIR"
}
trap cleanup EXIT

echo "Creating test venv..."
python3 -m venv "$VENV_DIR"

echo "Installing dependencies..."
# The venv's bundled pip installs a hash-locked file; an unpinned
# `--upgrade pip` would pull whatever pip release is newest.
"$VENV_DIR/bin/pip" install --quiet --require-hashes -r "$BACKEND_DIR/requirements.txt"
"$VENV_DIR/bin/pip" install --quiet --require-hashes -r "$BACKEND_DIR/requirements-dev.txt"

echo "Running tests..."
"$VENV_DIR/bin/python" -m pytest "$SCRIPT_DIR" -v --tb=short
