#!/bin/sh
# Go variant of rec_race.sh. Usage (in /root/replay): THREADED=1 N=200 sh go_rec_race.sh
# Own ports (8101, 8102, replay 7550) and an own Redis on 6390, so that other sessions on the same machine do not clash.
# The service is go_racedemo/main.go (go_tsrv_tag): it sets the Date header itself, from DTR_DATE_FILE during replay.
# No clock shim: Go reads the clock from the vDSO and bypasses libc.
RP=6390
PA=8101
PB=8102
CMD="./go_clkrace"
OUT="go_clk.bin"
if [ -n "$THREADED" ]; then OUT="go_clk_t.bin"; CONC="--concurrent --free SETINFO"; MATCH="--match content --free SETINFO"; fi
rm -f "$OUT"
# Own redis binary (go_redis6390) so that the recorder only follows our processes (-p replaces the default list)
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
echo "state after recording: $(redis-cli -p $RP get stock)"
kill $A $B
sleep 1
kill -INT $REC
wait $REC
cat go_rec.err
ls -l "$OUT"
RPID=$(redis-cli -p $RP info server | sed -n 's/^process_id:\([0-9]*\).*/\1/p')
echo "--- cluster replay go (without shim: Go uses the vDSO)"
timeout 200 python3 replay_cluster.py "$OUT" $CONC --dep-pid "$RPID" --service "$A=$CMD {port}" --service "$B=$CMD {port}" \
  --dep 127.0.0.1:$RP --dep-env REDIS_PORT --init "redis-cli -p $RP set stock 10" --check "redis-cli -p $RP get stock"
echo "--- replay of service A only"
timeout 200 python3 replay.py "$OUT" $MATCH --pid $A --port 7550 --cmd "$CMD {port}" --env "REDIS_PORT={stub}"
redis-cli -p $RP shutdown nosave >/dev/null 2>&1
