#!/bin/bash
# Lokale controle van Ruby en PHP: server + client in twee containers, geen root nodig.
set -u
cd "$(dirname "$0")"
IMG=ubuntu-multi2:24.04
NET=t2
docker network create "$NET" >/dev/null 2>&1

check() {
  local name=$1 port=$2 srvcmd=$3 clicmd=$4
  docker rm -f "s_$name" >/dev/null 2>&1
  docker run -d --name "s_$name" --network "$NET" -v "$PWD":/work -w /work "$IMG" $srvcmd "$port" 1 >/dev/null
  for _ in $(seq 1 30); do docker logs "s_$name" 2>&1 | grep -q PIDS && break; sleep 1; done
  echo "[$name client]"
  docker run --rm --network "$NET" -v "$PWD":/work -w /work "$IMG" $clicmd "$port" 3 "s_$name" 2>&1 | tail -2
  docker wait "s_$name" >/dev/null
  echo "[$name server]"
  docker logs "s_$name" 2>&1 | tail -2
  docker rm -f "s_$name" >/dev/null 2>&1
}

check ruby 39401 "ruby rubydemo.rb server" "ruby rubydemo.rb client"
check php 39402 "php phpdemo.php server" "php phpdemo.php client"
docker network rm "$NET" >/dev/null 2>&1
