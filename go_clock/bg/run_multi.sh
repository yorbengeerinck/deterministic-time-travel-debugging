#!/bin/bash
# Two services with background goroutines that increment a shared counter through Redis (app5, bgmulti).
# Recording with the kernel recorder; cluster replay with the coordinator (order across services).
# Runs on the test machine in /root/bgclock/app5. Build: see docs/development-log.md (follow-up 5).
cd /root/bgclock/app5 || exit 1
RP=6392
PA=8401
PB=8402
N=${N:-40}
OUT=multi.bin
rm -f "$OUT"
[ -x ./bgredis6392 ] || cp /root/bgclock/app4/bgredis6391 ./bgredis6392
redis-cli -p $RP ping >/dev/null 2>&1 || ./bgredis6392 --port $RP --save "" --appendonly no --daemonize yes >/dev/null
sleep 1
redis-cli -p $RP set counter 0 >/dev/null
/root/replay/recorder -p bgmulti -p bgredis6392 "$OUT" 2>rec.err & REC=$!
sleep 2
DTR_TAG_ADDR=127.0.0.1:9 REDIS_PORT=$RP BG_TICKS=${TICKS:-100} BG_SLEEP_US=1000 ./bgmulti $PA >svc_a.out 2>&1 & A=$!
DTR_TAG_ADDR=127.0.0.1:9 REDIS_PORT=$RP BG_TICKS=${TICKS:-100} BG_SLEEP_US=1000 ./bgmulti $PB >svc_b.out 2>&1 & B=$!
sleep 1
python3 ../client3.py $PA $PB "$N" rec_multi.txt
echo "counter after recording: $(redis-cli -p $RP get counter)"
sleep 1
kill $A $B 2>/dev/null; sleep 1
kill -INT $REC; wait $REC
ls -l "$OUT"
RPID=$(redis-cli -p $RP info server | sed -n 's/^process_id:\([0-9]*\).*/\1/p')
SA=$(sed -n 's/PIDS service=//p' svc_a.out); SB=$(sed -n 's/PIDS service=//p' svc_b.out)
echo "pids: redis=$RPID a=$A b=$B"
EXTRA=""; [ -n "$NOORDER" ] && EXTRA="--no-order"
echo "--- cluster replay ${NOORDER:+(negative control: without order)}"
timeout 400 python3 ../replay_cluster.py "$OUT" $EXTRA --dep-pid "$RPID" \
  --service "$A=./bgmulti {port}" --service "$B=./bgmulti {port}" \
  --dep 127.0.0.1:$RP --dep-env REDIS_PORT --init "redis-cli -p $RP set counter 0" --check "redis-cli -p $RP get counter" 2>&1 \
  | grep -v "answers to clients (body) equal" | tail -12
redis-cli -p $RP shutdown nosave >/dev/null 2>&1
