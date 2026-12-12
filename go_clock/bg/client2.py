#!/usr/bin/env python3
# Gelijktijdige client voor PoC 2: N verzoeken (sleutel 0..N-1 in X-Req) over C threads.
# Gebruik: python3 client2.py PORT N UITVOER CONCURRENCY MAX_JITTER_MS
# Het bestand is gesorteerd op sleutel, zodat runs direct vergeleken kunnen worden.
import random
import socket
import sys
import threading
import time
import urllib.request

port, n, out, conc, jit = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3], int(sys.argv[4]), float(sys.argv[5])

for _ in range(200):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
        break
    except OSError:
        time.sleep(0.05)

bodies = {}
lock = threading.Lock()


def worker(keys):
    for k in keys:
        if jit > 0:
            time.sleep(random.uniform(0, jit) / 1000.0)
        req = urllib.request.Request(f"http://127.0.0.1:{port}/", headers={"X-Req": str(k)})
        with urllib.request.urlopen(req, timeout=60) as r:
            body = r.read().decode().strip()
        with lock:
            bodies[k] = body


threads = [threading.Thread(target=worker, args=(range(i, n, conc),)) for i in range(conc)]
for t in threads:
    t.start()
for t in threads:
    t.join()

with open(out, "w") as f:
    f.write("\n".join(bodies[k] for k in sorted(bodies)) + "\n")
print(f"{len(bodies)} verzoeken ({conc} gelijktijdig) naar {out}")
