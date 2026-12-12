#!/bin/sh
# Race met Node-services die HTTPS spreken (TLS aan de serverkant), Redis in klare tekst.
# Opnemen en meteen naspelen. Gebruik (in /root/replay): sh rec_nodetls.sh   (N=500 THREADED=1 voor meer verzoeken)
# Vereist tls_key.pem en tls_cert.pem in /root/replay.
export TLS_KEY=/root/replay/tls_key.pem TLS_CERT=/root/replay/tls_cert.pem
CMD="node --require ./node_tag.js race_https.js {port}"
OUT=race_nodetls.bin
if [ -n "$THREADED" ]; then export THREADED; CONC="--concurrent --free SETINFO"; MATCH="--match inhoud --free SETINFO"; fi
redis-cli set stock 10 >/dev/null
./recorder -p node -p redis-server "$OUT" 2>rec_nodetls.err & REC=$!
sleep 2
NODETAG=1 node --require ./node_tag.js race_https.js 8001 >/dev/null 2>&1 & A=$!
NODETAG=1 node --require ./node_tag.js race_https.js 8002 >/dev/null 2>&1 & B=$!
sleep 2
CLIENT_TLS=1 python3 race_client.py "${N:-30}" 127.0.0.1:8001 127.0.0.1:8002
echo "stand na opname: $(redis-cli get stock)"
kill $A $B
sleep 1
kill -INT $REC
wait $REC
cat rec_nodetls.err
RPID=$(redis-cli info server | sed -n 's/^process_id:\([0-9]*\).*/\1/p')
timeout 300 python3 replay_cluster.py $OUT $CONC --dep-pid "$RPID" --service "$A=$CMD" --service "$B=$CMD" \
  --dep 127.0.0.1:6379 --dep-env REDIS_PORT --init "redis-cli set stock 10" --check "redis-cli get stock" --shim ./replay_clock.so
echo "--- replay van service A alleen"
timeout 300 python3 replay.py $OUT $MATCH --pid $A --cmd "$CMD" --env "REDIS_PORT={stub}" --shim ./replay_clock.so
