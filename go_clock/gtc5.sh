#!/bin/bash
# gtc4.sh N: N golven van 10 gelijktijdige verzoeken; klokwaarden per verbinding via DTRCLK
cd /root/goclock; rm -f gc.bin
/root/replay/recorder -p gotime gc.bin > gc.err 2>&1 & RC=$!
sleep 2
DTR_TAG_ADDR=127.0.0.1:9 timeout 600 ./gotime 8540 >/dev/null 2>&1 & SVC=$!
sleep 2
for g in $(seq 1 $1); do PIDS=""; for i in $(seq 1 10); do (timeout 10 bash -c 'exec 3<>/dev/tcp/127.0.0.1/8540; printf "GET / HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n" >&3; cat <&3 >/dev/null') & PIDS="$PIDS $!"; done; wait $PIDS; done
sleep 1; kill $SVC; wait $SVC 2>/dev/null
kill -INT $RC; while kill -0 $RC 2>/dev/null; do sleep 0.5; done
PID=$(python3 -I -c "
import sys; sys.path.insert(0, '/root/replay')
from recfile import read_bin
import collections
c = collections.Counter(e['pid'] for e in read_bin('gc.bin') if e['pid'] != 0)
print(c.most_common(1)[0][0])")
echo "golven=$1 pid=$PID"
timeout 250 python3 /root/replay/replay_cluster.py gc.bin --service "$PID=/root/goclock/gotime {port}" --dep 127.0.0.1:6379 --dep-env REDIS_PORT --shim /root/replay/replay_clock.so 2>&1 | tail -8
