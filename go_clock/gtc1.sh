#!/bin/bash
cd /root/goclock; rm -f gc.bin app_gc.clock
/root/replay/recorder -p gotime gc.bin > gc.err 2>&1 & RC=$!
sleep 2
DTR_CLOCK_REC=/root/goclock/app_gc.clock timeout 300 ./gotime 8540 >/dev/null 2>&1 & SVC=$!
sleep 2
for g in 1; do PIDS=""; for i in $(seq 1 10); do (timeout 10 bash -c "exec 3<>/dev/tcp/127.0.0.1/8540; printf \"GET / HTTP/1.1\\r\\nHost: x\\r\\nConnection: close\\r\\n\\r\\n\" >&3; cat <&3 >/dev/null") & PIDS="$PIDS $!"; done; wait $PIDS; done
sleep 1
echo "clock records after recording: $(( $(stat -c %s app_gc.clock) / 24 ))"
kill $SVC; sleep 1; kill -INT $RC; sleep 2
PID=$(python3 -I -c "
import sys; sys.path.insert(0, '/root/replay')
from recfile import read_bin
import collections
c = collections.Counter(e['pid'] for e in read_bin('gc.bin') if e['pid'] != 0)
print(c.most_common(1)[0][0])")
echo "pid=$PID"
timeout 200 python3 /root/replay/replay.py gc.bin --pid $PID --port 7541 --shim /root/replay/replay_clock.so --env "DTR_CLOCK_PLAY=/root/goclock/app_gc.clock" --cmd "/root/goclock/gotime {port}" 2>&1 | tail -4
