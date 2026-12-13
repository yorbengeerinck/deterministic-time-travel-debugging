#!/bin/bash
# Controleert per taal de cross-host run met de nieuwe recorder.
cd "$(dirname "$0")"
for l in python perl node ruby php java go c; do
  printf "%-7s " "$l"
  python3 rec_check.py "rec_${l}_164.bin" "rec_${l}_163.bin" 2>&1 | tail -1
done
