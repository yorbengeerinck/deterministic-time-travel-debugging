#!/bin/bash
# Herhaalt de replay van race_pool_r1 met tap-labels (standaard), om te zien of de lege antwoorden terugkomen.
cd /root/uv_koppeling || exit 1
redis-server --port 6490 --daemonize yes --save "" --appendonly no --dir /root/uv_koppeling --logfile /root/uv_koppeling/redis6490.log
sleep 1
export THREADED=1 POOL=4 JITTER=10 REDIS_PORT=6490
PA=$(sed -n 's/PIDS service=//p' race_pool_r1.A.log)
PB=$(sed -n 's/PIDS service=//p' race_pool_r1.B.log)
for i in 1 2 3 4; do
  redis-cli -p 6490 set stock 3 >/dev/null
  timeout 200 python3 replay/replay_cluster.py race_pool_r1.bin --concurrent --free SETINFO --dep-pid 52035 \
    --service "$PA=node race_pool.js {port}" --service "$PB=node race_pool.js {port}" \
    --dep 127.0.0.1:6490 --dep-env REDIS_PORT --init "redis-cli -p 6490 set stock 3" \
    --check "redis-cli -p 6490 get stock" --tap /root/uv_koppeling/uvtap > "rr1_$i.log" 2>&1
  pkill -INT uvtap
  sleep 1
  echo "run $i: $(grep -h doorgelaten "rr1_$i.log") | $(grep -h CLUSTER "rr1_$i.log") | lege antwoorden: $(grep -c "replay b''" "rr1_$i.log")"
done
redis-cli -p 6490 shutdown nosave 2>/dev/null
echo KLAAR
