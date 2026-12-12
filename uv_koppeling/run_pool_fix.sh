#!/bin/bash
# Pool-test opnieuw, met de owner_for-fix in de eigen kopie (replay/replay.py). Opnamen: race_pool_r1..r3.bin.
cd /root/uv_koppeling || exit 1
python3 - <<'PY'
p = "replay/replay.py"
s = open(p, encoding="utf-8").read()
old = """        owner = tags.owner_next(port)
        if owner is not None:
            return owner
    owner = clock.owner_of(port) if clock else None"""
new = """        owner = tags.owner_next(port)  # een label (ook None) is verbruikt: niet nog een keer lezen
        return owner if owner is not None or not clock else clock.owner_of(port)
    owner = clock.owner_of(port) if clock else None"""
if old in s:
    open(p, "w", encoding="utf-8").write(s.replace(old, new))
    print("fix toegepast")
else:
    print("fix al aanwezig")
PY
OUT=pool_fix_results.txt
: > "$OUT"
export THREADED=1 POOL=4 JITTER=10 REDIS_PORT=6490
redis-server --port 6490 --daemonize yes --save "" --appendonly no --dir /root/uv_koppeling --logfile /root/uv_koppeling/redis6490.log
sleep 1
for R in 1 2 3; do
  NAME="race_pool_r${R}"
  PA=$(sed -n 's/PIDS service=//p' "$NAME.A.log")
  PB=$(sed -n 's/PIDS service=//p' "$NAME.B.log")
  for MODE in tap tapfifo control; do
    EXTRA=()
    if [ "$MODE" != control ]; then EXTRA=(--tap /root/uv_koppeling/uvtap); fi
    if [ "$MODE" = tapfifo ]; then export LABEL_FIFO=1; else unset LABEL_FIFO; fi
    redis-cli -p 6490 set stock 3 >/dev/null
    timeout 200 python3 replay/replay_cluster.py "$NAME.bin" --concurrent --free SETINFO --dep-pid 52035 \
      --service "$PA=node race_pool.js {port}" --service "$PB=node race_pool.js {port}" \
      --dep 127.0.0.1:6490 --dep-env REDIS_PORT --init "redis-cli -p 6490 set stock 3" \
      --check "redis-cli -p 6490 get stock" "${EXTRA[@]}" > "fix_$NAME.$MODE.log" 2>&1
    RC=$?
    pkill -INT uvtap 2>/dev/null
    sleep 1
    unset LABEL_FIFO
    {
      echo "-- $NAME $MODE rc=$RC"
      grep -h -E "doorgelaten|CLUSTER-REPLAY|labeler-statistiek|antwoorden aan clients" "fix_$NAME.$MODE.log" | sed 's/^/   /'
    } >> "$OUT"
  done
done
redis-cli -p 6490 shutdown nosave 2>/dev/null
echo KLAAR >> "$OUT"
