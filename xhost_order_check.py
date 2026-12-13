"""Is the order between hosts right? The replay sorts requests on the send time on every host (two clocks).
The truth is the order in which Redis received them (one clock, from the recording of the Redis host).

Usage: python3 xhost_order_check.py race_ha.bin race_hb.bin PID_A PID_B
"""
import sys

from recfile import read_bin
from replay import sessions_of

host_a, host_b = read_bin(sys.argv[1]), read_bin(sys.argv[2])
redis_pid = next(e["pid"] for e in host_a if e["kind"] == "recv" and b"stock" in e["data"]
                 and any(x["pid"] == e["pid"] and x["kind"] == "accept" for x in host_a)
                 and e["pid"] != int(sys.argv[3]))
server = [[(d, t) for k, d, t in s["segs"] if k == "recv"] for s in sessions_of(host_a, redis_pid) if s["dir"] == "in"]
rows = []  # (send time at the service, receive time at Redis, service)
for name, events, pid in (("A", host_a, int(sys.argv[3])), ("B", host_b, int(sys.argv[4]))):
    sent = [(d, t) for s in sessions_of(events, pid) if s["dir"] == "out" for k, d, t in s["segs"] if k == "send"]
    match = [c for c in server if [d for d, _ in c] == [d for d, _ in sent]]
    if not match:
        sys.exit(f"no Redis connection found that matches service {name}")
    rows += [(ts, tr, name) for (_, ts), (_, tr) in zip(sent, match[0])]
    server.remove(match[0])
by_send = [r[2] for r in sorted(rows)]
by_redis = [r[2] for r in sorted(rows, key=lambda r: r[1])]
wrong = sum(1 for x, y in zip(by_send, by_redis) if x != y)
for name in "AB":
    d = sorted((tr - ts) / 1e6 for ts, tr, n in rows if n == name)
    print(f"service {name}: ontvangst min verzending: min {d[0]:.2f} ms, mediaan {d[len(d) // 2]:.2f} ms, max {d[-1]:.2f} ms")
print(f"{len(rows)} requests, {wrong} places where the order by send time differs from that at Redis")
