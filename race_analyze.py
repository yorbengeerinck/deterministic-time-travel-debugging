"""Analysis of the recording of the race demo.

Reads the recorder recording (binary, recfile.read_bin) of the Redis host and shows which
GET and SET commands of which service (pid) overlap. A race is visible when two services read
the same stock before either of them writes it back.

Usage: python3 race_analyze.py recording.bin
"""
import sys
from collections import defaultdict

from recfile import read_bin


def resp_cmd(data):
    """Get the Redis command from a RESP message, e.g. b'GET' or b'SET stock 9'."""
    parts = [p for p in data.split(b"\r\n") if p and not p.startswith((b"*", b"$"))]
    return b" ".join(parts).decode("utf-8", "replace") if parts else ""


def main(path):
    events = read_bin(path)
    # only the requests the services send to Redis (send on the service pids)
    by_pid = defaultdict(list)
    for e in events:
        data = e["data"]
        if e["kind"] == "send" and (b"GET" in data or b"SET" in data):
            by_pid[e["pid"]].append((e["tai"], resp_cmd(data)))

    # CLIENT SETINFO is noise of the Redis client; leave it out
    timeline = sorted((t, pid, cmd) for pid, lst in by_pid.items() for t, cmd in lst
                      if not cmd.startswith("CLIENT"))
    print("timeline of GET/SET on stock (time in ms, service pid, command):")
    t0 = timeline[0][0] if timeline else 0
    for t, pid, cmd in timeline:
        print(f"  {(t - t0) / 1e6:9.3f} ms  pid {pid:>8}  {cmd}")

    gets = [(t, pid) for t, pid, cmd in timeline if cmd == "GET stock"]
    sets = [(t, pid, cmd) for t, pid, cmd in timeline if cmd.startswith("SET stock")]

    # lost update: two SETs with the same value from different services
    writes = defaultdict(set)
    for _, pid, cmd in sets:
        writes[cmd.split()[-1]].add(pid)
    dups = {v: len(p) for v, p in writes.items() if len(p) > 1}

    print(f"\nGET stock: {len(gets)}, SET stock: {len(sets)}")
    print("SET values written back by more than one service (lost update):")
    for v, n in sorted(dups.items(), key=lambda x: -int(x[0])):
        print(f"  value {v}: written by {n} services")


if __name__ == "__main__":
    main(sys.argv[1])
