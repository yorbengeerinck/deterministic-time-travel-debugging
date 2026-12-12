#!/bin/bash
# Meerdere services (app5, bgmulti) met gedeelde Redis-teller en gedeelde volgorde.
# Gebruik: SVCS=3 N=60 TICKS=100 CONC=0 ./run_multi_n.sh   (CONC=1: verzoeken gelijktijdig, replay met --concurrent)
cd /root/bgclock/app5 || exit 1
RP=6393
SVCS=${SVCS:-3}
N=${N:-60}
OUT=multin.bin
rm -f "$OUT"
[ -x ./bgredis6393 ] || cp /root/bgclock/app4/bgredis6391 ./bgredis6393
redis-cli -p $RP ping >/dev/null 2>&1 || ./bgredis6393 --port $RP --save "" --appendonly no --daemonize yes >/dev/null
sleep 1
redis-cli -p $RP set counter 0 >/dev/null
/root/replay/recorder -p bgmulti -p bgredis6393 "$OUT" 2>recn.err & REC=$!
sleep 2
PORTS=(); PIDS=()
for i in $(seq 1 $SVCS); do
  P=$((8500 + i)); PORTS+=($P)
  DTR_TAG_ADDR=127.0.0.1:9 REDIS_PORT=$RP BG_TICKS=${TICKS:-100} BG_SLEEP_US=1000 ./bgmulti $P >svcn_$i.out 2>&1 & PIDS+=($!)
done
sleep 1
if [ "${CONC:-0}" = 1 ]; then
  python3 - "$N" "${PORTS[@]}" <<'PY'
import sys, threading, urllib.request, socket, time
n = int(sys.argv[1]); ports = [int(p) for p in sys.argv[2:]]
for p in ports:
    for _ in range(200):
        try:
            socket.create_connection(("127.0.0.1", p), timeout=1).close(); break
        except OSError:
            time.sleep(0.05)
def go(i):
    urllib.request.urlopen(f"http://127.0.0.1:{ports[i % len(ports)]}/", timeout=120).read()
ts = [threading.Thread(target=go, args=(i,)) for i in range(n)]
[t.start() for t in ts]; [t.join() for t in ts]
print(f"{n} verzoeken gelijktijdig over {len(ports)} services")
PY
else
  python3 ../client_n.py "$N" recn.txt "${PORTS[@]}"
fi
echo "teller na opname: $(redis-cli -p $RP get counter)"
sleep 1
for p in "${PIDS[@]}"; do kill $p 2>/dev/null; done; sleep 1
kill -INT $REC; wait $REC
RPID=$(redis-cli -p $RP info server | sed -n 's/^process_id:\([0-9]*\).*/\1/p')
SVC_ARGS=()
for i in $(seq 1 $SVCS); do
  SVC_ARGS+=(--service "${PIDS[$((i-1))]}=./bgmulti {port}")
done
echo "opname: $SVCS services, pid redis=$RPID, services ${SVC_ARGS[*]}"
EXTRA=""; [ "${CONC:-0}" = 1 ] && EXTRA="--concurrent"
timeout 400 python3 ../replay_cluster.py "$OUT" $EXTRA --dep-pid "$RPID" "${SVC_ARGS[@]}" \
  --dep 127.0.0.1:$RP --dep-env REDIS_PORT --init "redis-cli -p $RP set counter 0" --check "redis-cli -p $RP get counter" 2>&1 \
  | grep -v "antwoorden aan clients (body) gelijk" | tail -12
redis-cli -p $RP shutdown nosave >/dev/null 2>&1
