#!/bin/bash
# Lokale controle van pydemo, perldemo en tcpdemo (C): server + client in twee containers, geen root.
set -u
cd "$(dirname "$0")"
IMG=ubuntu-multi2:24.04
NET=t3
docker network create "$NET" >/dev/null 2>&1

check() {
  local name=$1 port=$2 srvcmd=$3 clicmd=$4
  docker rm -f "s_$name" >/dev/null 2>&1
  docker run -d --name "s_$name" --network "$NET" -v "$PWD":/work -w /work "$IMG" bash -c "$srvcmd" >/dev/null
  for _ in $(seq 1 60); do docker logs "s_$name" 2>&1 | grep -q PIDS && break; sleep 1; done
  echo "[$name client]"
  docker run --rm --network "$NET" -v "$PWD":/work -w /work "$IMG" bash -c "$clicmd" 2>&1 | tail -2
  docker wait "s_$name" >/dev/null
  echo "[$name server]"
  docker logs "s_$name" 2>&1 | tail -2
  docker rm -f "s_$name" >/dev/null 2>&1
}

check python 39306 "python3 pydemo.py server 39306 1" "python3 pydemo.py client 39306 3 s_python"
check perl 39307 "perl perldemo.pl server 39307 1" "perl perldemo.pl client 39307 3 s_perl"
check c 39308 "gcc -O0 -pthread -o /tmp/tsrv tcpdemo.c && /tmp/tsrv server 39308 1" "gcc -O0 -pthread -o /tmp/tcli tcpdemo.c && /tmp/tcli client 39308 1 3 s_c"
docker network rm "$NET" >/dev/null 2>&1
