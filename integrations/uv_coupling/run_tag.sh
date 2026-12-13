#!/bin/bash
# REFERENCE (with preload, so outside the study): pool recordings with node_tag.js, replay with the labels from the service.
# Goal: show whether an identity per request from the JS context solves the pool problem.
cd /root/uv_koppeling || exit 1
OUT=tag_results.txt
: > "$OUT"
redis-server --port 6490 --daemonize yes --save "" --appendonly no --dir /root/uv_koppeling --logfile /root/uv_koppeling/redis6490.log
sleep 1
export POOL=4 JITTER=10 REDIS_PORT=6490
for R in 1 2 3; do
  NAME="tag_r${R}"
  redis-cli -p 6490 set stock 3 >/dev/null
  RPID=$(redis-cli -p 6490 info server | sed -n 's/^process_id:\([0-9]*\).*/\1/p')
  /root/replay/recorder -p node -p redis-server "$NAME.bin" 2> "$NAME.rec.err" &
  RECPID=$!
  sleep 2
  DTR_TAG_ADDR=127.0.0.1:9 node --require ./node_tag.js race_pool.js 8601 > "$NAME.A.log" 2>&1 & A=$!
  DTR_TAG_ADDR=127.0.0.1:9 node --require ./node_tag.js race_pool.js 8602 > "$NAME.B.log" 2>&1 & B=$!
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
    --service "$PA=node --require ./node_tag.js race_pool.js {port}" --service "$PB=node --require ./node_tag.js race_pool.js {port}" \
    --dep 127.0.0.1:6490 --dep-env REDIS_PORT --init "redis-cli -p 6490 set stock 3" \
    --check "redis-cli -p 6490 get stock" > "$NAME.replay.log" 2>&1
  RC=$?
  {
    echo "-- $NAME recording: $(cat "$NAME.client.txt") rc=$RC"
    grep -h -E "let through|CLUSTER-REPLAY|answers to clients|different" "$NAME.replay.log" | sed 's/^/   /'
  } >> "$OUT"
done
redis-cli -p 6490 shutdown nosave 2>/dev/null
echo KLAAR >> "$OUT"
