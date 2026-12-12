#!/bin/bash
# Redis-race met achtergrond-goroutines (app4 = go_clockrace + bg-goroutines). Draait op testDTTD in /root/bgclock/app4.
# Opname met de kernel-recorder (/root/replay/recorder), cluster-replay met Redis als afhankelijkheid.
# THREADED=1: verzoeken overlappen (gelijktijdige replay, zoals de bestaande race-test).
cd /root/bgclock/app4 || exit 1
RP=6391
PA=8301
CMD="./bgracesvc"
OUT="rr.bin"
N=${N:-40}
CONC=""; FREE=""
if [ -n "$THREADED" ]; then OUT="rr_t.bin"; CONC="--concurrent --free SETINFO"; FREE="--free SETINFO"; fi
rm -f "$OUT"
[ -x ./bgredis6391 ] || cp /usr/bin/redis-server ./bgredis6391
redis-cli -p $RP ping >/dev/null 2>&1 || ./bgredis6391 --port $RP --save "" --appendonly no --daemonize yes >/dev/null
sleep 1
redis-cli -p $RP set stock 10 >/dev/null
/root/replay/recorder -p bgracesvc -p bgredis6391 "$OUT" 2>rec.err & REC=$!
sleep 2
DTR_TAG_ADDR=127.0.0.1:9 REDIS_PORT=$RP THREADED=$THREADED $CMD $PA >svc.out 2>&1 & A=$!
sleep 2
python3 /root/replay/race_client.py "$N" 127.0.0.1:$PA 127.0.0.1:$PA
echo "stand na opname: $(redis-cli -p $RP get stock)"
kill $A; sleep 1
kill -INT $REC; wait $REC
ls -l "$OUT"
RPID=$(redis-cli -p $RP info server | sed -n 's/^process_id:\([0-9]*\).*/\1/p')
echo "--- cluster-replay (THREADED=${THREADED:-0})"
timeout 300 python3 ../replay_cluster.py "$OUT" $CONC --dep-pid "$RPID" --service "$A=$CMD {port}" \
  --dep 127.0.0.1:$RP --dep-env REDIS_PORT --init "redis-cli -p $RP set stock 10" --check "redis-cli -p $RP get stock" 2>&1 \
  | grep -v "antwoorden aan clients (body) gelijk" | tail -8
redis-cli -p $RP shutdown nosave >/dev/null 2>&1
