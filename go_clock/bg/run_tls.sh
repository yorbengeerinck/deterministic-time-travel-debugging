#!/bin/bash
# Incoming TLS: the service (bgtls, app6) speaks TLS, the tag layer records the plaintext (TAG=1), the kernel recorder
# records the traffic, and the cluster replay plays the client with TLS (connect_service).
# Note: the background goroutines must do the same number of ticks in recording and replay (BG_TICKS, passed to the replay).
cd /root/bgclock/app6 || exit 1
N=${N:-40}
TICKS=300
rm -f tls.bin
/root/replay/recorder -p bgtls tls.bin 2>tls_rec.err & REC=$!
sleep 2
TAG=1 DTR_TAG_ADDR=127.0.0.1:9 BG_TICKS=$TICKS BG_SLEEP_US=10000 ./bgtls 18601 >svc_tls.out 2>&1 & S=$!
sleep 1
python3 ../client_tls.py 18601 "$N" tls_rec_bodies.txt
sleep 3   # let the background goroutines finish, so that recording and replay have the same ticks
kill $S; wait $S 2>/dev/null
sleep 1
kill -INT $REC; wait $REC
echo "recording: $(ls -l tls.bin | awk "{print \$5}") bytes, service pid $S"
head -2 tls_rec_bodies.txt
export BG_TICKS=$TICKS BG_SLEEP_US=10000
timeout 200 python3 -u ../replay_cluster.py tls.bin --service "$S=./bgtls {port}" --dep 127.0.0.1:9 --dep-env DEP_PORT_UNUSED 2>&1 | grep "CLUSTER-REPLAY\|equal to\|DIFFER" | cut -c1-200
echo "--- negative control (without recorded order)"
timeout 200 python3 -u ../replay_cluster.py tls.bin --no-order --service "$S=./bgtls {port}" --dep 127.0.0.1:9 --dep-env DEP_PORT_UNUSED 2>&1 | grep "CLUSTER-REPLAY\|DIFFER" | cut -c1-200
