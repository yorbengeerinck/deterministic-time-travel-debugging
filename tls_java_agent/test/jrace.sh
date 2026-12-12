#!/bin/bash
# Java-race met de agent (labels), zonder klok-shim. Gebruik: sh jrace.sh N   (env THREADED=1 voor threads)
N=${1:-30}; cd /root/replay
JF="--add-exports java.base/jdk.internal.org.objectweb.asm=ALL-UNNAMED --add-opens java.base/java.net=ALL-UNNAMED --add-opens java.base/java.io=ALL-UNNAMED --add-opens java.base/sun.nio.ch=ALL-UNNAMED -Djava.net.preferIPv4Stack=true"
CMD="java $JF -javaagent:/root/javatls/agent/dtr-agent.jar -cp racedemo RaceApp"
javac -d racedemo racedemo/RaceApp.java || exit 1
redis-cli set stock 10 >/dev/null
rm -f jrace.bin; ./recorder -p java -p redis-server jrace.bin 2>jrace_rec.err & REC=$!
sleep 2
DTR_TAG_ADDR=127.0.0.1:9 $CMD 8001 >/dev/null 2>&1 & A=$!
DTR_TAG_ADDR=127.0.0.1:9 $CMD 8002 >/dev/null 2>&1 & B=$!
sleep 3
python3 race_client.py $N 127.0.0.1:8001 127.0.0.1:8002
echo "stand na opname: $(redis-cli get stock)"
kill $A $B; sleep 1; kill -INT $REC; wait $REC
RPID=$(redis-cli info server | sed -n "s/^process_id:\([0-9]*\).*/\1/p")
echo "--- replay (zonder shim)"
timeout 250 python3 replay_cluster.py jrace.bin --concurrent --free SETINFO --dep-pid "$RPID" --service "$A=$CMD {port}" --service "$B=$CMD {port}" --dep 127.0.0.1:6379 --dep-env REDIS_PORT --init "redis-cli set stock 10" --check "redis-cli get stock" 2>&1 | grep -E "doorgelaten|IDENTIEK|WIJKT|antwoorden|niet alle|rror|vastgelopen|overgeslagen|stand"
