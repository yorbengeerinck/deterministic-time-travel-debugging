#!/bin/sh
# Race met Node-services die via TLS met Redis praten. Redis luistert op 6392 (klare tekst, voor de stand) en 6393 (TLS).
# Opnemen en meteen naspelen. Gebruik (in /root/replay): N=500 THREADED=1 sh rec_outtls.sh
# Vereist tls_cert.pem en tls_key.pem in /root/replay (het testcertificaat is ook de CA).
export TLS_CERT=/root/replay/tls_cert.pem TLS_KEY=/root/replay/tls_key.pem REDIS_CA=/root/replay/tls_cert.pem
export DTR_DEP_TLS=1
OUT=race_outtls.bin
if [ -n "$THREADED" ]; then export THREADED; CONC="--concurrent --free SETINFO"; MATCH="--match inhoud --free SETINFO"; fi
redis-cli -p 6392 set stock 10 >/dev/null
./recorder -p node -p redis-server "$OUT" 2>rec_outtls.err &
REC=$!
sleep 2
REDIS_PORT=6393 NODETAG=1 node --require ./node_tag.js race_redis_tls.js 8001 >/dev/null 2>&1 &
A=$!
REDIS_PORT=6393 NODETAG=1 node --require ./node_tag.js race_redis_tls.js 8002 >/dev/null 2>&1 &
B=$!
sleep 2
python3 race_client.py "${N:-30}" 127.0.0.1:8001 127.0.0.1:8002
echo "stand na opname: $(redis-cli -p 6392 get stock)"
kill $A $B
sleep 1
kill -INT $REC
wait $REC
cat rec_outtls.err
RPID=$(redis-cli -p 6392 info server | sed -n 's/^process_id:\([0-9]*\).*/\1/p')
CMD="env DEP_PLAIN=1 REDIS_CA=/root/replay/tls_cert.pem node --require ./node_tag.js race_redis_tls.js {port}"
timeout 300 python3 replay_cluster.py $OUT $CONC --dep-pid "$RPID" --service "$A=$CMD" --service "$B=$CMD" \
  --dep 127.0.0.1:6393 --dep-env REDIS_PORT --init "redis-cli -p 6392 set stock 10" --check "redis-cli -p 6392 get stock" --shim ./replay_clock.so
echo "--- replay van service A alleen"
timeout 300 python3 replay.py $OUT $MATCH --pid $A --cmd "$CMD" --env "REDIS_PORT={stub}" --shim ./replay_clock.so
