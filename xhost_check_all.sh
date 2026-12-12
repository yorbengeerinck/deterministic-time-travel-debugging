#!/bin/bash
# Controleert per taal de cross-host-run (client op test, server op test2).
cd "$(dirname "$0")"
for l in python perl node ruby php java go c; do
  printf "%-7s " "$l"
  python3 xhost_check.py "xhost_${l}_164.txt" "xhost_${l}_163.txt" 2>&1 | tail -1
done
