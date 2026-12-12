#!/bin/sh
# Neemt de race op één host op en speelt ze meteen opnieuw af. Gebruik (in /root/replay): sh rec_race.sh py|node|go|java|ruby|php|perl|c
case "$1" in
  py)   CMD="python3 race_app.py" ;;
  express) CMD="node ${NODETAG:+--require ./node_tag.js} race_express.js" ;;
  node) CMD="node ${NODETAG:+--require ./node_tag.js} race_app.js" ;;
  go)   CMD="./go_tsrv_plain"; RECFLAGS="${RECFLAGS:--p go_tsrv_plain -p redis-server}" ;;  # gebouwd met go_overlay/ (Date uit DTR_DATE_FILE)
  java) javac -d racedemo racedemo/RaceApp.java || exit 1; CMD="java -cp racedemo RaceApp" ;;
  ruby) CMD="ruby racedemo/race_app.rb" ;;
  php)  CMD="php racedemo/race_app.php" ;;
  perl) CMD="perl racedemo/race_app.pl" ;;
  c)    gcc -O2 -Wall -pthread -o racedemo/tcli racedemo/race_app.c || exit 1; CMD="./racedemo/tcli" ;;
  *)    echo "gebruik: $0 py|node|express|go|java|ruby|php|perl|c"; exit 2 ;;
esac
OUT="race_$1.bin"
# NODETAG=1 sh rec_race.sh node: met de preload node_tag.js (labels voor de replay)
# THREADED=1 sh rec_race.sh <taal>: services met threads (PHP: een proces per verzoek), een Redis-verbinding per verzoek
# PREFORK=4 sh rec_race.sh py: vier processen per service op dezelfde poort (zoals gunicorn)
if [ -n "$THREADED$PREFORK" ]; then OUT="race_$1_t.bin"; CONC="--concurrent --free SETINFO"; MATCH="--match inhoud --free SETINFO"; fi
# RECFLAGS: extra opties voor de recorder (bv. -p python3 -p redis-server)
# KLOKOP=1: de services draaien ook bij de opname met de shim, die elke kloklezing bewaart in $OUT.clock
rm -f "$OUT.clock"
if [ -n "$KLOKOP" ]; then PRE="env LD_PRELOAD=$PWD/replay_clock.so RECORD_CLOCK_FILE=$PWD/$OUT.clock"; fi
redis-cli set stock 10 >/dev/null
./recorder $RECFLAGS "$OUT" 2>"rec_$1.err" & REC=$!
sleep 2
$PRE $CMD 8001 >/dev/null 2>&1 & A=$!
$PRE $CMD 8002 >/dev/null 2>&1 & B=$!
sleep 2
python3 race_client.py "${N:-30}" 127.0.0.1:8001 127.0.0.1:8002
echo "stand na opname: $(redis-cli get stock)"
kill $A $B
sleep 1
kill -INT $REC
wait $REC
cat "rec_$1.err"
ls -l "$OUT"
RPID=$(redis-cli info server | sed -n 's/^process_id:\([0-9]*\).*/\1/p')
for SHIM in "--shim ./replay_clock.so" ""; do
  echo "--- cluster-replay $1 $SHIM"
  timeout 200 python3 replay_cluster.py "$OUT" $CONC --dep-pid "$RPID" --service "$A=$CMD {port}" --service "$B=$CMD {port}" \
    --dep 127.0.0.1:6379 --dep-env REDIS_PORT --init "redis-cli set stock 10" --check "redis-cli get stock" $SHIM
done
echo "--- replay van service A alleen"
timeout 200 python3 replay.py "$OUT" $MATCH --pid $A --port 7450 --cmd "$CMD {port}" --env "REDIS_PORT={stub}" --shim ./replay_clock.so
