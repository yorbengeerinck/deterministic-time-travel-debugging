#!/bin/bash
# Final measurement: per variant three recordings (stock 3, N=40, two services, no preload), each with three replays:
#   tap      = labels from the libuv tap, certain owners only (default)
#   tapfifo  = same, but with the fifo guess on (LABEL_FIFO=1)
#   control  = without labels (clock fallback)
# Results: final_results.txt. Run with: nohup bash run_final.sh > run_final.out 2>&1 &
cd /root/uv_koppeling || exit 1
OUT=final_results.txt
: > "$OUT"
redis-server --port 6490 --daemonize yes --save "" --appendonly no --dir /root/uv_koppeling --logfile /root/uv_koppeling/redis6490.log
sleep 1
for V in race_app race_pool; do
  for R in 1 2 3; do
    NAME="${V}_r${R}"
    export THREADED=1 POOL=4 JITTER=10 REDIS_PORT=6490
    redis-cli -p 6490 set stock 3 >/dev/null
    RPID=$(redis-cli -p 6490 info server | sed -n 's/^process_id:\([0-9]*\).*/\1/p')
    /root/replay/recorder -p node -p redis-server "$NAME.bin" 2> "$NAME.rec.err" &
    RECPID=$!
    sleep 2
    node "$V.js" 8601 > "$NAME.A.log" 2>&1 & A=$!
    node "$V.js" 8602 > "$NAME.B.log" 2>&1 & B=$!
    sleep 2
    python3 race_client.py 40 127.0.0.1:8601 127.0.0.1:8602 > "$NAME.client.txt" 2>&1
    sleep 1
    kill $A $B
    sleep 1
    kill -INT $RECPID
    wait $RECPID
    PA=$(sed -n 's/PIDS service=//p' "$NAME.A.log")
    PB=$(sed -n 's/PIDS service=//p' "$NAME.B.log")
    echo "== $NAME recording: redis $RPID, services $PA $PB, $(cat "$NAME.client.txt")" >> "$OUT"
    SVC=(--service "$PA=node $V.js {port}" --service "$PB=node $V.js {port}")
    COMMON=(--concurrent --free SETINFO --dep-pid "$RPID" "${SVC[@]}" --dep 127.0.0.1:6490 --dep-env REDIS_PORT
            --init "redis-cli -p 6490 set stock 3" --check "redis-cli -p 6490 get stock")
    for MODE in tap tapfifo control; do
      EXTRA=()
      if [ "$MODE" != control ]; then EXTRA=(--tap /root/uv_koppeling/uvtap); fi
      if [ "$MODE" = tapfifo ]; then export LABEL_FIFO=1; else unset LABEL_FIFO; fi
      timeout 200 python3 replay/replay_cluster.py "$NAME.bin" "${COMMON[@]}" "${EXTRA[@]}" > "$NAME.$MODE.log" 2>&1
      RC=$?
      pkill -INT uvtap 2>/dev/null
      sleep 1
      unset LABEL_FIFO
      {
        echo "-- $NAME $MODE rc=$RC"
        grep -E "CLUSTER-REPLAY|labeler-statistiek|antwoorden aan clients|anders" "$NAME.$MODE.log" | sed 's/^/   /'
      } >> "$OUT"
    done
  done
done
redis-cli -p 6490 shutdown nosave 2>/dev/null
echo KLAAR >> "$OUT"
