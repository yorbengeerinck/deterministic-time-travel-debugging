#!/bin/sh
# Go-variant van rec_race.sh. Gebruik (in /root/replay): THREADED=1 N=200 sh go_rec_race.sh
# Eigen poorten (8101, 8102, replay 7550) en een eigen Redis op 6390, zodat andere sessies op dezelfde VM niet botsen.
# De service is go_racedemo/main.go (go_tsrv_tag): die zet de Date-header zelf, uit DTR_DATE_FILE bij de replay.
# Geen klok-shim: Go leest de klok uit de vDSO en omzeilt libc.
RP=6390
PA=8101
PB=8102
CMD="./go_clkrace"
OUT="go_clk.bin"
if [ -n "$THREADED" ]; then OUT="go_clk_t.bin"; CONC="--concurrent --free SETINFO"; MATCH="--match inhoud --free SETINFO"; fi
rm -f "$OUT"
# Eigen redis-binary (go_redis6390) zodat de recorder alleen onze processen volgt (-p vervangt de standaardlijst)
[ -x ./go_redis6390 ] || cp /usr/bin/redis-server ./go_redis6390
redis-cli -p $RP ping >/dev/null 2>&1 || ./go_redis6390 --port $RP --save "" --appendonly no --daemonize yes >/dev/null
sleep 1
redis-cli -p $RP set stock 10 >/dev/null
./recorder -p go_clkrace -p go_redis6390 "$OUT" 2>"go_rec.err" & REC=$!
sleep 2
DTR_TAG_ADDR=127.0.0.1:9 REDIS_PORT=$RP $CMD $PA >/dev/null 2>&1 & A=$!
DTR_TAG_ADDR=127.0.0.1:9 REDIS_PORT=$RP $CMD $PB >/dev/null 2>&1 & B=$!
sleep 2
python3 race_client.py "${N:-30}" 127.0.0.1:$PA 127.0.0.1:$PB
echo "stand na opname: $(redis-cli -p $RP get stock)"
kill $A $B
sleep 1
kill -INT $REC
wait $REC
cat go_rec.err
ls -l "$OUT"
RPID=$(redis-cli -p $RP info server | sed -n 's/^process_id:\([0-9]*\).*/\1/p')
echo "--- cluster-replay go (zonder shim: Go gebruikt de vDSO)"
timeout 200 python3 replay_cluster.py "$OUT" $CONC --dep-pid "$RPID" --service "$A=$CMD {port}" --service "$B=$CMD {port}" \
  --dep 127.0.0.1:$RP --dep-env REDIS_PORT --init "redis-cli -p $RP set stock 10" --check "redis-cli -p $RP get stock"
echo "--- replay van service A alleen"
timeout 200 python3 replay.py "$OUT" $MATCH --pid $A --port 7550 --cmd "$CMD {port}" --env "REDIS_PORT={stub}"
redis-cli -p $RP shutdown nosave >/dev/null 2>&1
