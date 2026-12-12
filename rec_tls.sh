#!/bin/sh
# Race met TLS overal: HTTPS naar de services (A in Python, B in PHP) en TLS naar een tijdelijke Redis.
# Bij de replay blijft HTTPS aan (de nagespeelde client spreekt dan TLS), TLS naar Redis gaat uit.
# Gebruik (in /root/replay): sh rec_tls.sh   (N=200; THREADED=1: threads in Python, een proces per verzoek in PHP)
# Andere services: A_SVC="ruby racedemo/race_app.rb" B_SVC="perl racedemo/race_app.pl" sh rec_tls.sh
A_SVC="${A_SVC:-python3 race_app.py}"
B_SVC="${B_SVC:-php racedemo/race_app.php}"
D=/tmp/tls_race
if [ -n "$THREADED" ]; then CONC="--concurrent --free SETINFO"; MATCH="--match inhoud --free SETINFO"; fi
mkdir -p $D
[ -f $D/server.pem ] || { openssl req -x509 -newkey rsa:2048 -nodes -days 7 -subj /CN=localhost \
  -keyout $D/server.key -out $D/server.crt 2>/dev/null && cat $D/server.crt $D/server.key > $D/server.pem; }
redis-server --port 6392 --tls-port 6393 --tls-cert-file $D/server.crt --tls-key-file $D/server.key \
  --tls-ca-cert-file $D/server.crt --tls-auth-clients no --save '' --daemonize yes >/dev/null
sleep 1
redis-cli -p 6392 set stock 10 >/dev/null
OUT=race_tls.bin
# KLOKOP=1: de services draaien ook bij de opname met de shim, die elke kloklezing bewaart in $OUT.clock
rm -f "$OUT.clock"
if [ -n "$KLOKOP" ]; then PRE="env LD_PRELOAD=$PWD/replay_clock.so RECORD_CLOCK_FILE=$PWD/$OUT.clock"; fi
./recorder $OUT 2>rec_tls.err & REC=$!
sleep 2
export TLS_CERT=$D/server.pem
REDIS_TLS=1 REDIS_PORT=6393 $PRE $A_SVC 8001 >/dev/null 2>&1 & A=$!
REDIS_TLS=1 REDIS_PORT=6393 $PRE $B_SVC 8002 >/dev/null 2>&1 & B=$!
sleep 2
CLIENT_TLS=1 python3 race_client.py "${N:-30}" 127.0.0.1:8001 127.0.0.1:8002
echo "stand na opname: $(redis-cli -p 6392 get stock)"
kill $A $B
sleep 1
kill -INT $REC
wait $REC
cat rec_tls.err
RPID=$(redis-cli -p 6392 info server | sed -n 's/^process_id:\([0-9]*\).*/\1/p')
for SHIM in "--shim ./replay_clock.so" ""; do
  echo "--- cluster-replay TLS $SHIM"
  timeout 200 python3 replay_cluster.py $OUT --dep-pid "$RPID" --service "$A=$A_SVC {port}" \
    --service "$B=$B_SVC {port}" --dep 127.0.0.1:6392 --dep-env REDIS_PORT \
    --init "redis-cli -p 6392 set stock 10" --check "redis-cli -p 6392 get stock" $SHIM $CONC
done
echo "--- replay van service A alleen"
timeout 200 python3 replay.py $OUT --pid $A $MATCH --cmd "$A_SVC {port}" --env "REDIS_PORT={stub}" --shim ./replay_clock.so
echo "--- replay van service B alleen"
timeout 200 python3 replay.py $OUT --pid $B $MATCH --cmd "$B_SVC {port}" --env "REDIS_PORT={stub}" --shim ./replay_clock.so
redis-cli -p 6392 shutdown nosave
