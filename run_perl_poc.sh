#!/bin/bash
# Perl-scenario: server en client als Perl in eigen containers, getraceerd met dezelfde probes.
# Schrijft eigen bestanden (uprobe_bpf_perl.txt, uprobe_app_perl_*.txt) zodat andere runs blijven staan.
# Draai met: sudo bash run_perl_poc.sh [MSGS]   (standaard 3 berichten)
set -u
cd "$(dirname "$0")"
MSGS=${1:-3}
IMG=ubuntu-local:24.04
NET=tracenet
BPF_LOG=uprobe_bpf_perl.txt

docker rm -f psrv pcli >/dev/null 2>&1
docker network create "$NET" >/dev/null 2>&1

docker run -d --name psrv --network "$NET" -v "$PWD":/work -w /work "$IMG" \
  perl perldemo.pl server 39123 1 >/dev/null
for _ in $(seq 1 60); do
  docker logs psrv 2>&1 | grep -q "PIDS server" && break
  sleep 1
done

SRV_PID=$(docker inspect -f '{{.State.Pid}}' psrv)
sed "s#/usr/lib/x86_64-linux-gnu/libc.so.6#/proc/$SRV_PID/root/usr/lib/x86_64-linux-gnu/libc.so.6#g" \
  trace.bt > trace_perl.bt

timeout 120 bpftrace trace_perl.bt > "$BPF_LOG" 2>&1 &
BT=$!
sleep 4

docker run -d --name pcli --network "$NET" -v "$PWD":/work -w /work "$IMG" \
  perl perldemo.pl client 39123 "$MSGS" psrv >/dev/null

docker wait psrv pcli >/dev/null
docker logs psrv > uprobe_app_perl_srv.txt 2>&1
docker logs pcli > uprobe_app_perl_cli.txt 2>&1
sleep 2
kill -INT "$BT" 2>/dev/null
wait "$BT" 2>/dev/null
echo "--- klaar: $BPF_LOG, uprobe_app_perl_srv.txt, uprobe_app_perl_cli.txt"
