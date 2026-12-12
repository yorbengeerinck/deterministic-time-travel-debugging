"""Analyse van de opname van de race-demo.

Leest de recorder-opname (binair, recfile.read_bin) van de Redis-host en laat zien welke
GET- en SET-commando's van welke service (pid) elkaar overlappen. Een race is zichtbaar als twee
services dezelfde voorraad lezen voordat een van beide hem terugschrijft.

Gebruik: python3 race_analyze.py opname.bin
"""
import sys
from collections import defaultdict

from recfile import read_bin


def resp_cmd(data):
    """Haal het Redis-commando uit een RESP-bericht, bv. b'GET' of b'SET stock 9'."""
    parts = [p for p in data.split(b"\r\n") if p and not p.startswith((b"*", b"$"))]
    return b" ".join(parts).decode("utf-8", "replace") if parts else ""


def main(path):
    events = read_bin(path)
    # alleen de verzoeken die de services naar Redis sturen (send op de service-pids)
    by_pid = defaultdict(list)
    for e in events:
        data = e["data"]
        if e["kind"] == "send" and (b"GET" in data or b"SET" in data):
            by_pid[e["pid"]].append((e["tai"], resp_cmd(data)))

    # CLIENT SETINFO is ruis van de Redis-client; die laten we weg
    timeline = sorted((t, pid, cmd) for pid, lst in by_pid.items() for t, cmd in lst
                      if not cmd.startswith("CLIENT"))
    print("tijdlijn van GET/SET op stock (tijd in ms, service-pid, commando):")
    t0 = timeline[0][0] if timeline else 0
    for t, pid, cmd in timeline:
        print(f"  {(t - t0) / 1e6:9.3f} ms  pid {pid:>8}  {cmd}")

    gets = [(t, pid) for t, pid, cmd in timeline if cmd == "GET stock"]
    sets = [(t, pid, cmd) for t, pid, cmd in timeline if cmd.startswith("SET stock")]

    # lost update: twee SET's met dezelfde waarde van verschillende services
    writes = defaultdict(set)
    for _, pid, cmd in sets:
        writes[cmd.split()[-1]].add(pid)
    dups = {v: len(p) for v, p in writes.items() if len(p) > 1}

    print(f"\nGET stock: {len(gets)}, SET stock: {len(sets)}")
    print("SET-waarden die door meer dan een service zijn teruggeschreven (lost update):")
    for v, n in sorted(dups.items(), key=lambda x: -int(x[0])):
        print(f"  waarde {v}: door {n} services geschreven")


if __name__ == "__main__":
    main(sys.argv[1])
