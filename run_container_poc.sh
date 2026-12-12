#!/bin/bash
# Containers-scenario: server en client draaien elk in een eigen container (eigen netwerk-
# en pid-namespace) op hetzelfde Docker-netwerk. bpftrace traceert de libc van de servercontainer
# via /proc/<host-pid>/root; containers van dezelfde image delen die libc-inode.
# Vereist: image ubuntu-local:24.04 (zie README), Docker, root voor bpftrace.
# Draai met: sudo bash run_container_poc.sh [THREADS] [MSGS]   (standaard 4 threads, 3 berichten)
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

# 1. Server starten en wachten tot hij luistert
docker run -d --name srv --network "$NET" -v "$PWD":/work -w /work "$IMG" \
  bash -c "gcc -O0 -pthread -o /tmp/tsrv tcpdemo.c && exec /tmp/tsrv server 39123 $THREADS" >/dev/null
for _ in $(seq 1 60); do
  docker logs srv 2>&1 | grep -q "PIDS server" && break
  sleep 1
done

# 2. Host-pid van de servercontainer en een trace met het libc-pad van die container
SRV_PID=$(docker inspect -f '{{.State.Pid}}' srv)
sed "s#/usr/lib/x86_64-linux-gnu/libc.so.6#/proc/$SRV_PID/root/usr/lib/x86_64-linux-gnu/libc.so.6#g" \
  trace.bt > trace_container.bt

# 3. bpftrace starten, dan de client
timeout 120 bpftrace trace_container.bt > "$BPF_LOG" 2>&1 &
BT=$!
sleep 4

docker run -d --name cli --network "$NET" -v "$PWD":/work -w /work "$IMG" \
  bash -c "gcc -O0 -pthread -o /tmp/tcli tcpdemo.c && exec /tmp/tcli client 39123 $THREADS $MSGS srv" >/dev/null

# 4. Wachten tot beide containers klaar zijn, logs bewaren, bpftrace stoppen
docker wait srv cli >/dev/null
docker logs srv > uprobe_app_srv.txt 2>&1
docker logs cli > uprobe_app_cli.txt 2>&1
sleep 2
kill -INT "$BT" 2>/dev/null
wait "$BT" 2>/dev/null
echo "--- klaar: $BPF_LOG, $PWD/uprobe_app_srv.txt, uprobe_app_cli.txt"
