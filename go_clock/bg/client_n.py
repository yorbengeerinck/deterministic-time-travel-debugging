#!/usr/bin/env python3
# Sequentiële client voor meerdere services: N verzoeken, om en om over de opgegeven poorten.
# Gebruik: python3 client_n.py N UITVOER POORT [POORT ...]
import socket
import sys
import time
import urllib.request

n, out, ports = int(sys.argv[1]), sys.argv[2], [int(p) for p in sys.argv[3:]]
for p in ports:
    for _ in range(200):
        try:
            socket.create_connection(("127.0.0.1", p), timeout=1).close()
            break
        except OSError:
            time.sleep(0.05)
bodies = []
for i in range(n):
    p = ports[i % len(ports)]
    with urllib.request.urlopen(f"http://127.0.0.1:{p}/", timeout=60) as r:
        bodies.append(r.read().decode().strip())
open(out, "w").write("\n".join(bodies) + "\n")
print(f"{n} verzoeken over {len(ports)} services naar {out}")
