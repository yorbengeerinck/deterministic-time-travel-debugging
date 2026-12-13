#!/bin/sh
# Race with two gunicorn services (each a master with 4 workers). Usage (in /root/replay): sh rec_gunicorn.sh
# Andere workers: W="-k gthread --threads 8 -w 2" sh rec_gunicorn.sh
W="${W:--w 4}"
CMD="gunicorn $W -b 0.0.0.0:{port} race_wsgi:app"
OUT=race_gunicorn.bin
# KLOKOP=1: the services also run with the shim during recording, which stores every clock read in $OUT.clock
rm -f "$OUT.clock"
if [ -n "$KLOKOP" ]; then PRE="env LD_PRELOAD=$PWD/replay_clock.so RECORD_CLOCK_FILE=$PWD/$OUT.clock"; fi
redis-cli set stock 10 >/dev/null
./recorder $OUT 2>rec_gunicorn.err & REC=$!
sleep 2
$PRE gunicorn $W -b 0.0.0.0:8001 race_wsgi:app >/dev/null 2>&1 & A=$!
$PRE gunicorn $W -b 0.0.0.0:8002 race_wsgi:app >/dev/null 2>&1 & B=$!
sleep 3
python3 race_client.py "${N:-30}" 127.0.0.1:8001 127.0.0.1:8002
echo "state after recording: $(redis-cli get stock)"
kill $A $B
sleep 2
kill -INT $REC
wait $REC
cat rec_gunicorn.err
RPID=$(redis-cli info server | sed -n 's/^process_id:\([0-9]*\).*/\1/p')
for SHIM in "--shim ./replay_clock.so" ""; do
  echo "--- cluster-replay gunicorn $SHIM"
  timeout 200 python3 replay_cluster.py $OUT --concurrent --free SETINFO --dep-pid "$RPID" --service "$A=$CMD" --service "$B=$CMD" \
    --dep 127.0.0.1:6379 --dep-env REDIS_PORT --init "redis-cli set stock 10" --check "redis-cli get stock" $SHIM
done
echo "--- replay of service A only"
timeout 200 python3 replay.py $OUT --match content --free SETINFO --pid $A --cmd "$CMD" --env "REDIS_PORT={stub}" --shim ./replay_clock.so
