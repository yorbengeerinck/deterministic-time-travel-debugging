#!/bin/sh
# Python asyncio race with HTTPS to the client and TLS to Redis: record and replay right away.
# Runs on the test machine in /root/tls_go_java (own ports 6412/6413 for Redis, 8611/8612 for the services).
# Usage: N=30 sh rec_py.sh        (N=200 for the second measurement)
# Recorder, replay and client are copies from /root/replay (read-only source), so other sessions do not touch them.
set -u
cd "$(dirname "$0")"
N="${N:-30}"
ROOT=$PWD
BIN=$PWD/bin
mkdir -p "$BIN" redis certs
# Own test certificate with SAN (see rec_go.sh).
[ -f certs/cert.pem ] || openssl req -x509 -newkey rsa:2048 -nodes -days 7 -subj /CN=localhost \
  -addext "subjectAltName=DNS:localhost,IP:127.0.0.1" -addext "basicConstraints=critical,CA:TRUE" \
  -keyout certs/key.pem -out certs/cert.pem 2>/dev/null
CERT=$ROOT/certs/cert.pem
KEY=$ROOT/certs/key.pem
OUT=$ROOT/py_$N.bin
RPORT=6412; TPORT=6413; A_PORT=8611; B_PORT=8612
cp -u /root/replay/recorder /root/replay/replay_clock.so /root/replay/replay.py /root/replay/replay_cluster.py \
  /root/replay/recfile.py /root/replay/race_client.py "$BIN"/ 2>/dev/null
cd "$BIN"

redis-server --port $RPORT --tls-port $TPORT --tls-cert-file $CERT --tls-key-file $KEY \
  --tls-ca-cert-file $CERT --tls-auth-clients no --save '' --dir "$ROOT/redis" \
  --pidfile "$ROOT/redis/redis.pid" --logfile "$ROOT/redis/redis.log" --daemonize yes >/dev/null
sleep 1
redis-cli -p $RPORT set stock 10 >/dev/null

export TLS_CERT=$CERT TLS_KEY=$KEY REDIS_CA=$CERT REDIS_PORT=$TPORT
./recorder -p python3 -p redis-server "$OUT" 2>"$ROOT/rec_py_$N.err" & REC=$!
sleep 2
PYTHONPATH=$ROOT/py TAG=1 python3 $ROOT/py/svc.py $A_PORT >/dev/null 2>"$ROOT/svc_a.err" & A=$!
PYTHONPATH=$ROOT/py TAG=1 python3 $ROOT/py/svc.py $B_PORT >/dev/null 2>"$ROOT/svc_b.err" & B=$!
sleep 2
CLIENT_TLS=1 python3 race_client.py "$N" 127.0.0.1:$A_PORT 127.0.0.1:$B_PORT
echo "state after recording: $(redis-cli -p $RPORT get stock)"
kill $A $B
sleep 1
kill -INT $REC
wait $REC
cat "$ROOT/rec_py_$N.err"
# The proxy of the replay speaks TLS to the real Redis (like rec_outtls.sh)
export DTR_DEP_TLS=1
RPID=$(redis-cli -p $RPORT info server | sed -n 's/^process_id:\([0-9]*\).*/\1/p')
CMD="env DEP_PLAIN=1 TLS_CERT=$CERT TLS_KEY=$KEY python3 $ROOT/py/svc.py {port}"
echo "--- cluster replay (Python asyncio, TLS to Redis through the stub)"
timeout 300 python3 replay_cluster.py "$OUT" --dep-pid "$RPID" --service "$A=$CMD" --service "$B=$CMD" \
  --dep 127.0.0.1:$TPORT --dep-env REDIS_PORT --init "redis-cli -p $RPORT set stock 10" \
  --check "redis-cli -p $RPORT get stock" --shim ./replay_clock.so
echo "--- replay of service A only"
timeout 300 python3 replay.py "$OUT" --pid $A --cmd "$CMD" --env "REDIS_PORT={stub}" --shim ./replay_clock.so
redis-cli -p $RPORT shutdown nosave >/dev/null 2>&1
