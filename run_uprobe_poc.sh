#!/bin/bash
# Proof-of-concept: uprobes op libc terwijl drie testdiensten draaien:
#   1. Python: testservice.py met 10 clients (aparte processen)
#   2. C: tsrv (server) en tcli (client met 4 threads), zelfde binary onder twee namen
# Probes staan in trace.bt. Draai met: sudo bash run_uprobe_poc.sh   (bpftrace vereist root)
set -u
cd "$(dirname "$0")"
BPF_LOG=uprobe_bpf.txt
APP_LOG=uprobe_app.txt
APP_C_LOG=uprobe_app_c.txt

gcc -O0 -pthread -o tsrv tcpdemo.c && cp tsrv tcli || { echo "gcc faalde"; exit 1; }

timeout 120 bpftrace trace.bt > "$BPF_LOG" 2>&1 &
BT=$!
sleep 4

python3 testservice.py 10 3 > "$APP_LOG" 2>&1

./tsrv server 39123 4 > "$APP_C_LOG" 2>&1 &
SRV=$!
sleep 1
./tcli client 39123 4 3 >> "$APP_C_LOG" 2>&1
wait "$SRV" 2>/dev/null

sleep 2
kill -INT "$BT" 2>/dev/null
wait "$BT" 2>/dev/null
echo "--- bpftrace: $BPF_LOG   python-app: $APP_LOG   c-app: $APP_C_LOG" >> "$BPF_LOG"
cat "$BPF_LOG"
