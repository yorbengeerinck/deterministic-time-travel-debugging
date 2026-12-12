#!/usr/bin/env python3
# Sequentiële client voor twee services: N verzoeken, om en om naar PORT_A en PORT_B.
# Gebruik: python3 client3.py PORT_A PORT_B N UITVOER
import socket
import sys
import time
import urllib.request

pa, pb, n, out = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
for p in (pa, pb):
    for _ in range(200):
        try:
            socket.create_connection(("127.0.0.1", p), timeout=1).close()
            break
        except OSError:
            time.sleep(0.05)
bodies = []
for i in range(n):
    p = pa if i % 2 == 0 else pb
    with urllib.request.urlopen(f"http://127.0.0.1:{p}/", timeout=60) as r:
        bodies.append(r.read().decode().strip())
open(out, "w").write("\n".join(bodies) + "\n")
print(f"{n} verzoeken (om en om) naar {out}")
