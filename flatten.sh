#!/bin/sh
# Tests and experiment scripts expect every file side by side (as on the test machines). This copies the
# repository folders back into that one working directory. Usage: sh flatten.sh [DIR]   (default _flat)
set -e
cd "$(dirname "$0")"
out=${1:-_flat}
mkdir -p "$out"
for d in recorder replay simulator tests tracers examples experiments data integrations; do cp -R "$d/." "$out/"; done
rm -rf "$out/uv_koppeling" && mv "$out/uv_coupling" "$out/uv_koppeling"
