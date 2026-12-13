#!/bin/bash
# gt.sh: record gotime with 20 requests through the kernel recorder, then replay.py with the clock recording
cd /root/goclock; rm -f gt.bin gt.clock app_gt.clock
/root/replay/recorder -p gotime gt.bin > gt.err 2>&1 & RC=$!
sleep 2
DTR_CLOCK_REC=/root/goclock/app_gt.clock ./gotime 8530 >/dev/null 2>&1 & SVC=$!
sleep 2
for i in $(seq 1 20); do exec 3<>/dev/tcp/127.0.0.1/8530; printf "GET / HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n" >&3; cat <&3 >/dev/null; exec 3>&-; done
kill $SVC; wait $SVC 2>/dev/null
kill -INT $RC; wait $RC 2>/dev/null
PID=$(python3 -I -c "
import sys; sys.path.insert(0, '/root/replay')
from recfile import read_bin
import collections
c = collections.Counter(e['pid'] for e in read_bin('gt.bin') if e['pid'] != 0)
print(c.most_common(1)[0][0])")
echo "pid=$PID clock=$(stat -c %s app_gt.clock)"
timeout 250 python3 /root/replay/replay.py gt.bin --pid $PID --port 7531 --shim /root/replay/replay_clock.so --env "DTR_CLOCK_PLAY=/root/goclock/app_gt.clock" --cmd "/root/goclock/gotime {port}" 2>&1 | tail -4
