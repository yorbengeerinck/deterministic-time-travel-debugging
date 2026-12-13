#!/bin/sh
# Lost-update race between two ticket services sharing one stock in Redis: record it once, replay it exactly.
set -e
cd /app
echo "=== 1. Build the eBPF recorder against this kernel's BTF"
make -f Makefile.rec >/dev/null
# the sched tracepoints need tracefs, which containers do not mount by default
[ -e /sys/kernel/tracing/events ] || mount -t tracefs nodev /sys/kernel/tracing

demoredis --port 6379 --save "" --appendonly no --daemonize yes >/dev/null
sleep 1
redis-cli set stock 10 >/dev/null

echo "=== 2. Record: 30 concurrent buyers, 2 services, 10 tickets"
./recorder -s "" -p demosvc -p demoredis race.bin 2>recorder.log & REC=$!
sleep 2
demosvc race_app.py 8001 >a.log 2>&1 & SVC_A=$!
demosvc race_app.py 8002 >b.log 2>&1 & SVC_B=$!
sleep 1
python3 race_client.py 30 127.0.0.1:8001 127.0.0.1:8002
echo "stock left in Redis: $(redis-cli get stock)   (more than 10 sold = the race happened)"
kill $SVC_A $SVC_B 2>/dev/null || true
sleep 1
kill -INT $REC 2>/dev/null || { echo "recorder stopped early:"; cat recorder.log; exit 1; }
wait $REC
cat recorder.log
# The recorder sees kernel pids (which differ from container pids), so take them from the recording itself:
# services open outgoing sockets, the Redis started before the recorder only accepts.
read A B RPID <<EOF_PIDS
$(python3 -c '
from recfile import read_bin
ev = read_bin("race.bin")
out = {e["pid"] for e in ev if e["kind"] == "socket"}
acc = {e["pid"] for e in ev if e["kind"] == "accept"}
print(*sorted(acc & out), *(acc - out))')
EOF_PIDS

echo "=== 3. Who read and wrote the stock, in order"
python3 race_analyze.py race.bin | head -40

replay() {
  python3 replay_cluster.py race.bin --dep-pid "$RPID" \
    --service "$A=demosvc race_app.py {port}" --service "$B=demosvc race_app.py {port}" \
    --dep 127.0.0.1:6379 --dep-env REDIS_PORT --check "redis-cli get stock" "$@"
}
echo "=== 4. Replay the recording: same interleaving, same answers"
replay --init "redis-cli set stock 10"
echo "=== 5. Negative control: start from another stock, the replay must differ"
replay --init "redis-cli set stock 3" || true
