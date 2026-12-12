#!/bin/bash
# Cluster-test: opname met de kernel-recorder, daarna cluster-replay van de service met achtergrond-goroutines
# (app3). Draait op testDTTD in /root/bgclock. De recorder en replay-scripts komen uit /root/replay (alleen gelezen,
# de Python-bestanden worden gekopieerd naar /root/bgclock).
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
echo "opname: $(ls -l cl.bin | awk '{print $5}') bytes, pid van de service: $S"
head -2 rec_bodies.txt

for run in 1 2; do
  echo "--- cluster-replay $run (met opnamevolgorde)"
  timeout 300 python3 replay_cluster.py cl.bin --service "$S=./bgsvc {port}" --dep 127.0.0.1:9 --dep-env DEP_PORT_UNUSED 2>&1 | grep -v "^service .*antwoorden aan clients" | tail -4
  timeout 300 python3 replay_cluster.py cl.bin --service "$S=./bgsvc {port}" --dep 127.0.0.1:9 --dep-env DEP_PORT_UNUSED 2>&1 | grep "antwoorden aan clients" | cut -c1-90
done
echo "--- negatieve controle: zonder opnamevolgorde"
timeout 300 python3 replay_cluster.py cl.bin --no-order --service "$S=./bgsvc {port}" --dep 127.0.0.1:9 --dep-env DEP_PORT_UNUSED 2>&1 | grep -v "antwoorden aan clients (body) gelijk" | tail -6
