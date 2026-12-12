#!/bin/bash
# Route 1 testen: replay met --connmap (geen klant-attributie, geen labels) op de bestaande opnamen.
cd /root/uv_koppeling || exit 1
OUT=connmap_results.txt
: > "$OUT"
redis-server --port 6490 --daemonize yes --save "" --appendonly no --dir /root/uv_koppeling --logfile /root/uv_koppeling/redis6490.log
sleep 1
for V in race_pool race_app; do
  for R in 1 2 3; do
    NAME="${V}_r${R}"
    export THREADED=1 POOL=4 JITTER=10 REDIS_PORT=6490
    PA=$(sed -n 's/PIDS service=//p' "$NAME.A.log")
    PB=$(sed -n 's/PIDS service=//p' "$NAME.B.log")
    redis-cli -p 6490 set stock 3 >/dev/null
    timeout 200 python3 replay/replay_cluster.py "$NAME.bin" --concurrent --free SETINFO --connmap --dep-pid 52035 \
      --service "$PA=node $V.js {port}" --service "$PB=node $V.js {port}" \
      --dep 127.0.0.1:6490 --dep-env REDIS_PORT --init "redis-cli -p 6490 set stock 3" \
      --check "redis-cli -p 6490 get stock" > "connmap_$NAME.log" 2>&1
    RC=$?
    {
      echo "-- $NAME connmap rc=$RC"
      grep -h -E "doorgelaten|CLUSTER-REPLAY|antwoorden aan clients|anders|niet" "connmap_$NAME.log" | sed 's/^/   /'
    } >> "$OUT"
  done
done
redis-cli -p 6490 shutdown nosave 2>/dev/null
echo KLAAR >> "$OUT"
