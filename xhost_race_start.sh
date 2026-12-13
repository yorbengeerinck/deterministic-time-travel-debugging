#!/bin/sh
# Start the recorder and one race service on this host. Usage (in /root/replay):
#   sh xhost_race_start.sh a|b REDIS_HOST
# SVC="command" replaces the service (e.g. SVC="php racedemo/race_app.php 8002"; THREADED/PREFORK are passed on).
# KLOKOP=1: the service runs with the clock shim and stores its clock reads in race_h<a|b>.bin.clock
# a = Python service on port 8001 (with a temporary Redis on port 6390), b = Node service on port 8002.
cd /root/replay || exit 1
if [ "$1" = a ]; then
  redis-server --port 6390 --bind 127.0.0.1 "$2" --protected-mode no --save '' --daemonize yes >/dev/null
  sleep 1
  redis-cli -p 6390 set stock 10 >/dev/null
fi
rm -f "race_h$1.bin.clock"
if [ -n "$KLOKOP" ]; then PRE="env LD_PRELOAD=$PWD/replay_clock.so RECORD_CLOCK_FILE=$PWD/race_h$1.bin.clock"; fi
nohup ./recorder "race_h$1.bin" >/dev/null 2>"rec_h$1.err" &
echo $! > rec.pid
sleep 2
if [ "$1" = a ]; then DEFAULT="python3 race_app.py 8001"; else DEFAULT="node race_app.js 8002"; fi
REDIS_HOST="$2" REDIS_PORT=6390 nohup $PRE ${SVC:-$DEFAULT} >/dev/null 2>"svc_h$1.err" &
echo $! > svc.pid
sleep 2
echo "service $1 pid $(cat svc.pid)"
