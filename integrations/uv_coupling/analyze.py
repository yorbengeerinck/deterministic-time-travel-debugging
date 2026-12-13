"""Compares four linking rules on the libuv tap (uvtap, no instrumentation in the app) with the oracle.
Usage: python3 analyze.py NAME   (reads NAME_tap.txt and NAME_labels.txt)

Soorten gebeurtenissen uit uvtap (kind): 1 leesbericht (R), 2/3 schrijfactie (W), 4 sluiten (C),
5 uv_tcp_connect (K, outgoing connection), 6 uv_accept (K, incoming client).
Klanten zijn de geaccepteerde verbindingen (6); afhankelijkheden de uitgaande (5). Beide op stream-pointer,
because fds are reused. Every outgoing RESP write (starts with '*') gets an owner, in this order:
  sync:   uv__read is on a client (cur) at the moment of the write
  connection: the client being served (cur) when the outgoing connection was made
  learned: the last sync owner of that connection, if that client still waits for an answer
  fifo:   the oldest client that has a read but no answer yet
Oracle: the k-th node_tag label on outgoing fd F names the right client fd (for the measurement only).
"""
import sys
from collections import defaultdict

name = sys.argv[1]
ev = []
for line in open(f"{name}_tap.txt"):
    p = line.split()
    if len(p) < 10 or p[0] not in ("R", "W", "C", "K"):
        continue
    ev.append(dict(ts=int(p[1]), kind=int(p[4]), s=p[5], fd=int(p[6]), cur=p[7], curfd=int(p[8]),
                   hexdata=p[10] if len(p) > 10 else ""))
ev.sort(key=lambda e: e["ts"])
labels = defaultdict(list)
for line in open(f"{name}_labels.txt"):
    p = line.split()
    if len(p) == 5 and p[0] == "DTRTAG":
        labels[int(p[1])].append(int(p[3]))

clients = {}     # stream -> klant-fd, vanaf accept
deps = set()     # uitgaande verbindingen (connect), vanaf connect
conn_owner = {}  # outgoing stream -> client fd being served when it was made
learned = {}     # uitgaande stream -> klant-fd van de laatste sync-schrijf
pending = []     # (stream, fd) client reads without answer, oldest first
done = set()
seq = defaultdict(int)
res = defaultdict(lambda: defaultdict(int))
stats = defaultdict(int)
for e in ev:
    k, s = e["kind"], e["s"]
    if k == 4:  # sluiten
        clients.pop(s, None); deps.discard(s); conn_owner.pop(s, None); learned.pop(s, None); done.discard(s)
        pending[:] = [x for x in pending if x[0] != s]
    elif k == 6:
        clients[s] = e["fd"]
    elif k == 5:
        deps.add(s)
        conn_owner[s] = e["curfd"] if e["cur"] != "0" and e["cur"] in clients else None
    elif k == 1:  # R: leesbericht
        if s in clients and e["fd"] >= 0:
            clients[s] = e["fd"]  # fd is not always set yet at accept
        if s in clients and s not in done and all(x[0] != s for x in pending):
            pending.append((s, clients[s]))
    elif k in (2, 3):
        if e["hexdata"].startswith("485454") and s in clients:  # HTTP answer to the client
            done.add(s)
            pending[:] = [x for x in pending if x[0] != s]
        elif e["hexdata"].startswith("2a") and s in deps:  # uitgaande RESP-schrijf
            f = e["fd"]
            n = seq[f]; seq[f] += 1
            truth = labels[f][n] if n < len(labels[f]) else None
            sync = e["cur"] != "0" and e["cur"] in clients
            if sync:
                learned[s] = e["curfd"]
            lv = learned.get(s)
            lv_live = lv is not None and any(x[1] == lv for x in pending)  # geleerde klant wacht nog op antwoord
            cand = {
                "sync": e["curfd"] if sync else None,
                "verbinding": conn_owner.get(s),
                "geleerd": lv if lv_live else None,
                "fifo": pending[0][1] if pending else None,
            }
            stats["uitgaande schrijven"] += 1
            stats["sync (uv__read op klant)"] += int(sync)
            if truth is None:
                stats["without oracle label"] += 1
                continue
            order = ["sync", "verbinding", "geleerd", "fifo"]
            for rule in order:
                own = cand[rule]
                res[rule]["onbekend" if own is None else ("juist" if own == truth else "FOUT")] += 1
            combi = next((cand[r] for r in ["sync", "verbinding", "fifo"] if cand[r] is not None), None)
            res["combi"]["onbekend" if combi is None else ("juist" if combi == truth else "FOUT")] += 1
print(f"{name}: " + ", ".join(f"{k} {v}" for k, v in stats.items()) + f"; orakel-labels {sum(len(v) for v in labels.values())}")
for rule in ["sync", "verbinding", "geleerd", "fifo", "combi"]:
    print(f"  {rule}: " + ", ".join(f"{k} {v}" for k, v in res[rule].items()))
