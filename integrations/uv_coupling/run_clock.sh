#!/bin/bash
# Pool architecture study, step 2: recording and replay with a fixed seed (node --random-seed=42) and with the clock shim
# (replay_clock.so, like rec_race.sh with KLOKOP=1). Goal: are the timers (real clock) the remaining cause?
cd /root/uv_koppeling || exit 1
OUT=clock_results.txt
: > "$OUT"
redis-server --port 6490 --daemonize yes --save "" --appendonly no --dir /root/uv_koppeling --logfile /root/uv_koppeling/redis6490.log
sleep 1
export POOL=4 JITTER=10 REDIS_PORT=6490
SHIM=/root/replay/replay_clock.so
for R in 1 2 3; do
  NAME="clock_r${R}"
  rm -f "$NAME.bin.clock"
  redis-cli -p 6490 set stock 3 >/dev/null
  RPID=$(redis-cli -p 6490 info server | sed -n 's/^process_id:\([0-9]*\).*/\1/p')
  /root/replay/recorder -p node -p redis-server "$NAME.bin" 2> "$NAME.rec.err" &
  RECPID=$!
  sleep 2
  env LD_PRELOAD=$SHIM RECORD_CLOCK_FILE=$PWD/$NAME.bin.clock node --random-seed=42 race_pool.js 8601 > "$NAME.A.log" 2>&1 & A=$!
  env LD_PRELOAD=$SHIM RECORD_CLOCK_FILE=$PWD/$NAME.bin.clock node --random-seed=42 race_pool.js 8602 > "$NAME.B.log" 2>&1 & B=$!
  sleep 2
  python3 race_client.py 40 127.0.0.1:8601 127.0.0.1:8602 > "$NAME.client.txt" 2>&1
  sleep 1
  kill $A $B
  sleep 1
  kill -INT $RECPID
  wait $RECPID
  PA=$(sed -n 's/PIDS service=//p' "$NAME.A.log")
  PB=$(sed -n 's/PIDS service=//p' "$NAME.B.log")
  redis-cli -p 6490 set stock 3 >/dev/null
  timeout 200 python3 replay/replay_cluster.py "$NAME.bin" --concurrent --free SETINFO --dep-pid "$RPID" \
    --service "$PA=node --random-seed=42 race_pool.js {port}" --service "$PB=node --random-seed=42 race_pool.js {port}" \
    --dep 127.0.0.1:6490 --dep-env REDIS_PORT --init "redis-cli -p 6490 set stock 3" \
    --check "redis-cli -p 6490 get stock" --shim "$SHIM" > "$NAME.replay.log" 2>&1
  RC=$?
  {
    echo "-- $NAME recording: $(cat "$NAME.client.txt") rc=$RC"
    grep -h -E "let through|CLUSTER-REPLAY|answers to clients|different|skipped|stuck|clock" "$NAME.replay.log" | sed 's/^/   /'
  } >> "$OUT"
done
redis-cli -p 6490 shutdown nosave 2>/dev/null
echo KLAAR >> "$OUT"
