#!/bin/bash
# Cluster test: recording with the kernel recorder, then cluster replay of the service with background goroutines
# (app3). Runs on the test machine in /root/bgclock. The recorder and replay scripts come from /root/replay (only
# read, the Python files are copied to /root/bgclock).
cd /root/bgclock || exit 1
N=${N:-60}
C=${C:-1}
REC=/root/replay/recorder
rm -f cl.bin cl.err rec_bodies.txt

$REC -p bgsvc cl.bin 2>cl.err &
R=$!
sleep 2
DTR_TAG_ADDR=127.0.0.1:9 BG_TICKS=200 BG_SLEEP_US=1000 ./bgsvc 18201 >svc_rec.out 2>&1 &
S=$!
python3 client.py 18201 "$N" rec_bodies.txt 8
kill $S; wait $S 2>/dev/null
sleep 1
kill -INT $R; wait $R
echo "recording: $(ls -l cl.bin | awk '{print $5}') bytes, pid of the service: $S"
head -2 rec_bodies.txt

for run in 1 2; do
  echo "--- cluster replay $run (with recorded order)"
  timeout 300 python3 replay_cluster.py cl.bin --service "$S=./bgsvc {port}" --dep 127.0.0.1:9 --dep-env DEP_PORT_UNUSED 2>&1 | grep -v "^service .*answers to clients" | tail -4
  timeout 300 python3 replay_cluster.py cl.bin --service "$S=./bgsvc {port}" --dep 127.0.0.1:9 --dep-env DEP_PORT_UNUSED 2>&1 | grep "answers to clients" | cut -c1-90
done
echo "--- negative control: without recorded order"
timeout 300 python3 replay_cluster.py cl.bin --no-order --service "$S=./bgsvc {port}" --dep 127.0.0.1:9 --dep-env DEP_PORT_UNUSED 2>&1 | grep -v "answers to clients (body) equal" | tail -6
