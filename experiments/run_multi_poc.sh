#!/bin/bash
# Multi-language scenario: Node, Go and Java as server and client in their own containers.
# bpftrace (trace_sys.bt, syscall tracepoints) starts BEFORE the containers, so that every socket() and
# accept() is seen; otherwise the fd link is missing and those connections are lost.
# Run with: sudo bash run_multi_poc.sh
set -u
cd "$(dirname "$0")"
IMG=ubuntu-multi2:24.04
NET=multitest
BPF_LOG=uprobe_bpf_multi.txt
# trace_sys.bt uses tracepoint arguments and needs kernel headers (kconfig.h, generated/).
# The WSL headers are incomplete; the Ubuntu headers (see README) work for this.
KSRC=$(ls -d /usr/src/linux-headers-*-generic 2>/dev/null | head -1)
if [ -n "$KSRC" ]; then
  export BPFTRACE_KERNEL_SOURCE="$KSRC" BPFTRACE_KERNEL_BUILD="$KSRC"
fi

docker network create "$NET" >/dev/null 2>&1

timeout 600 bpftrace trace_sys.bt > "$BPF_LOG" 2>&1 &
BT=$!
sleep 4

run_lang() {
  local lang=$1 port=$2 srv=$3 cli=$4
  docker rm -f "srv_$lang" "cli_$lang" >/dev/null 2>&1
  docker run -d --name "srv_$lang" --network "$NET" -v "$PWD":/work -w /work "$IMG" bash -c "$srv" >/dev/null
  for _ in $(seq 1 90); do
    docker logs "srv_$lang" 2>&1 | grep -q "PIDS server" && break
    sleep 1
  done
  docker run -d --name "cli_$lang" --network "$NET" -v "$PWD":/work -w /work "$IMG" bash -c "$cli" >/dev/null
  docker wait "srv_$lang" "cli_$lang" >/dev/null
  docker logs "srv_$lang" > "uprobe_app_multi_${lang}_srv.txt" 2>&1
  docker logs "cli_$lang" > "uprobe_app_multi_${lang}_cli.txt" 2>&1
  docker rm -f "srv_$lang" "cli_$lang" >/dev/null 2>&1
}

run_lang node 39301 \
  "node nodedemo.js server 39301 1" \
  "node nodedemo.js client 39301 3 srv_node"
run_lang go 39302 \
  "cd /work/godemo && go build -o /tmp/tgo . && /tmp/tgo server 39302 1" \
  "cd /work/godemo && go build -o /tmp/tgo . && /tmp/tgo client 39302 3 srv_go"
run_lang java 39303 \
  "java JavaDemo.java server 39303 1" \
  "java JavaDemo.java client 39303 3 srv_java"
run_lang ruby 39304 \
  "ruby rubydemo.rb server 39304 1" \
  "ruby rubydemo.rb client 39304 3 srv_ruby"
run_lang php 39305 \
  "php phpdemo.php server 39305 1" \
  "php phpdemo.php client 39305 3 srv_php"
run_lang python 39306 \
  "python3 pydemo.py server 39306 1" \
  "python3 pydemo.py client 39306 3 srv_python"
run_lang perl 39307 \
  "perl perldemo.pl server 39307 1" \
  "perl perldemo.pl client 39307 3 srv_perl"
run_lang c 39308 \
  "gcc -O0 -pthread -o /tmp/tsrv tcpdemo.c && /tmp/tsrv server 39308 1" \
  "gcc -O0 -pthread -o /tmp/tcli tcpdemo.c && /tmp/tcli client 39308 1 3 srv_c"

sleep 2
kill -INT "$BT" 2>/dev/null
wait "$BT" 2>/dev/null
docker network rm "$NET" >/dev/null 2>&1
echo "--- done: $BPF_LOG and uprobe_app_multi_<language>_{srv,cli}.txt"
