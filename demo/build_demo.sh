#!/usr/bin/env bash
# Build the two versions of the demo shared library and put v1 at the active
# path. Safe to run on the host or inside the container.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT_DIR="${DEMO_DIR:-/tmp/libcheck-demo}"
mkdir -p "$OUT_DIR"

gcc -O2 -fPIC -shared -DLIB_VERSION=1 -o "$OUT_DIR/libdemo.v1.so" "$DIR/libdemo.c"
gcc -O2 -fPIC -shared -DLIB_VERSION=2 -o "$OUT_DIR/libdemo.v2.so" "$DIR/libdemo.c"
cp -f "$OUT_DIR/libdemo.v1.so" "$OUT_DIR/libdemo.so"

echo "built:"
ls -li "$OUT_DIR"/libdemo*.so
