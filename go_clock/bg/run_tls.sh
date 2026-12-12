#!/bin/bash
# Inkomende TLS: de service (bgtls, app6) praat TLS, de tag-laag legt de klare tekst vast (TAG=1), de kernel-recorder
# legt het verkeer vast, en de cluster-replay speelt de client na met TLS (connect_service).
# Let op: de achtergrond-goroutines moeten bij opname en replay evenveel tikken doen (BG_TICKS, meegegeven aan de replay).
cd /root/bgclock/app6 || exit 1
N=${N:-40}
TICKS=300
rm -f tls.bin
/root/replay/recorder -p bgtls tls.bin 2>tls_rec.err & REC=$!
sleep 2
TAG=1 DTR_TAG_ADDR=127.0.0.1:9 BG_TICKS=$TICKS BG_SLEEP_US=10000 ./bgtls 18601 >svc_tls.out 2>&1 & S=$!
sleep 1
python3 ../client_tls.py 18601 "$N" tls_rec_bodies.txt
sleep 3   # laat de achtergrond-goroutines klaar lopen, zodat opname en replay dezelfde tikken hebben
kill $S; wait $S 2>/dev/null
sleep 1
kill -INT $REC; wait $REC
echo "opname: $(ls -l tls.bin | awk "{print \$5}") bytes, service pid $S"
head -2 tls_rec_bodies.txt
export BG_TICKS=$TICKS BG_SLEEP_US=10000
timeout 200 python3 -u ../replay_cluster.py tls.bin --service "$S=./bgtls {port}" --dep 127.0.0.1:9 --dep-env DEP_PORT_UNUSED 2>&1 | grep "CLUSTER-REPLAY\|gelijk aan\|WIJKEN" | cut -c1-200
echo "--- negatieve controle (zonder opnamevolgorde)"
timeout 200 python3 -u ../replay_cluster.py tls.bin --no-order --service "$S=./bgtls {port}" --dep 127.0.0.1:9 --dep-env DEP_PORT_UNUSED 2>&1 | grep "CLUSTER-REPLAY\|WIJKEN" | cut -c1-200
