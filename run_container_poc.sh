#!/bin/bash
# Container scenario: server and client each run in their own container (own network
# and pid namespace) on the same Docker network. bpftrace traces the libc of the server container
# through /proc/<host-pid>/root; containers of the same image share that libc inode.
# Needs: image ubuntu-local:24.04 (see README), Docker, root for bpftrace.
# Run with: sudo bash run_container_poc.sh [THREADS] [MSGS]   (default 4 threads, 3 messages)
# Schaaltest: sudo bash run_container_poc.sh 50 20
set -u
cd "$(dirname "$0")"
THREADS=${1:-4}
MSGS=${2:-3}
IMG=ubuntu-local:24.04
NET=tracenet
BPF_LOG=uprobe_bpf.txt

docker rm -f srv cli >/dev/null 2>&1
docker network create "$NET" >/dev/null 2>&1

# 1. Start the server and wait until it listens
docker run -d --name srv --network "$NET" -v "$PWD":/work -w /work "$IMG" \
  bash -c "gcc -O0 -pthread -o /tmp/tsrv tcpdemo.c && exec /tmp/tsrv server 39123 $THREADS" >/dev/null
for _ in $(seq 1 60); do
  docker logs srv 2>&1 | grep -q "PIDS server" && break
  sleep 1
done

# 2. Host pid of the server container and a trace with the libc path of that container
SRV_PID=$(docker inspect -f '{{.State.Pid}}' srv)
sed "s#/usr/lib/x86_64-linux-gnu/libc.so.6#/proc/$SRV_PID/root/usr/lib/x86_64-linux-gnu/libc.so.6#g" \
  trace.bt > trace_container.bt

# 3. start bpftrace, then the client
timeout 120 bpftrace trace_container.bt > "$BPF_LOG" 2>&1 &
BT=$!
sleep 4

docker run -d --name cli --network "$NET" -v "$PWD":/work -w /work "$IMG" \
  bash -c "gcc -O0 -pthread -o /tmp/tcli tcpdemo.c && exec /tmp/tcli client 39123 $THREADS $MSGS srv" >/dev/null

# 4. Wait until both containers are done, keep the logs, stop bpftrace
docker wait srv cli >/dev/null
docker logs srv > uprobe_app_srv.txt 2>&1
docker logs cli > uprobe_app_cli.txt 2>&1
sleep 2
kill -INT "$BT" 2>/dev/null
wait "$BT" 2>/dev/null
echo "--- done: $BPF_LOG, $PWD/uprobe_app_srv.txt, uprobe_app_cli.txt"
