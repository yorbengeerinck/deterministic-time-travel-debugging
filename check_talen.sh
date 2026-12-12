#!/bin/bash
# Lokale controle van de nieuwe diensten (Node, Go, Java): server + client in twee containers.
# Geen root nodig; bpftrace komt later.
set -u
cd "$(dirname "$0")"
IMG=ubuntu-multi:24.04
NET=mtest
docker network create "$NET" >/dev/null 2>&1

check() {
  local name=$1 srv=$2 cli=$3
  docker rm -f "s_$name" >/dev/null 2>&1
  docker run -d --name "s_$name" --network "$NET" -v "$PWD":/work -w /work "$IMG" bash -c "$srv" >/dev/null
  for _ in $(seq 1 30); do docker logs "s_$name" 2>&1 | grep -q PIDS && break; sleep 1; done
  echo "[$name client]"
  docker run --rm --network "$NET" -v "$PWD":/work -w /work "$IMG" bash -c "$cli" 2>&1 | tail -2
  docker wait "s_$name" >/dev/null
  echo "[$name server]"
  docker logs "s_$name" 2>&1 | tail -2
  docker rm -f "s_$name" >/dev/null 2>&1
}

check node "node nodedemo.js server 39301 1" "node nodedemo.js client 39301 3 s_node"
check go "cd /work/godemo && go build -o /tmp/tgo . && /tmp/tgo server 39302 1" \
         "cd /work/godemo && go build -o /tmp/tgo . && /tmp/tgo client 39302 3 s_go"
check java "java JavaDemo.java server 39303 1" "java JavaDemo.java client 39303 3 s_java"

docker network rm "$NET" >/dev/null 2>&1
