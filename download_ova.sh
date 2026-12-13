#!/bin/bash
# Downloads the Ubuntu 24.04 cloud OVA (about 590 MB) into the scratchpad.
set -u
DEST="${DEST:-.}"
mkdir -p "$DEST"
curl -fL -o "$DEST/noble.ova" https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.ova
echo "exit=$?"
ls -la "$DEST/noble.ova"
