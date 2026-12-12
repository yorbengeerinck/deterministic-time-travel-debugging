#!/bin/sh
# Race met memcached als afhankelijkheid: opnemen en meteen afspelen. Gebruik (in /root/replay): sh rec_mc.sh
# THREADED=1 sh rec_mc.sh: services met threads
OUT=race_mc.bin
if [ -n "$THREADED" ]; then export THREADED; OUT=race_mc_t.bin; CONC=--concurrent; MATCH="--match inhoud"; fi
python3 mc.py set 10
./recorder "$OUT" 2>rec_mc.err & REC=$!
sleep 2
python3 race_mc.py 8001 >/dev/null 2>&1 & A=$!
python3 race_mc.py 8002 >/dev/null 2>&1 & B=$!
sleep 2
python3 race_client.py "${N:-30}" 127.0.0.1:8001 127.0.0.1:8002
echo "stand na opname: $(python3 mc.py get)"
kill $A $B
sleep 1
kill -INT $REC
wait $REC
cat rec_mc.err
MPID=$(pidof memcached)
for SHIM in "--shim ./replay_clock.so" ""; do
  echo "--- cluster-replay memcached $SHIM"
  timeout 200 python3 replay_cluster.py "$OUT" $CONC --dep-pid "$MPID" --service "$A=python3 race_mc.py {port}" \
    --service "$B=python3 race_mc.py {port}" --dep 127.0.0.1:11211 --dep-env DEP_PORT \
    --init "python3 mc.py set 10" --check "python3 mc.py get" $SHIM
done
echo "--- replay van service A alleen"
timeout 200 python3 replay.py "$OUT" $MATCH --pid $A --cmd "python3 race_mc.py {port}" --env "DEP_PORT={stub}" --shim ./replay_clock.so
