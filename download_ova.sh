#!/bin/bash
# Downloadt de Ubuntu 24.04 cloud-OVA (ca. 590 MB) naar de scratchpad.
set -u
DEST="${DEST:-.}"
mkdir -p "$DEST"
curl -fL -o "$DEST/noble.ova" https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.ova
echo "exit=$?"
ls -la "$DEST/noble.ova"
