#!/usr/bin/env python3
# Sequentiele client voor de bg-PoC: stuurt N verzoeken, schrijft de bodies (een per regel) naar een bestand.
# Gebruik: python3 client.py PORT N UITVOER MAX_JITTER_MS
# De readiness-check is een kale TCP-verbinding (geen HTTP-verzoek), zodat de handler-teller niet verschuift.
import random
import socket
import sys
import time
import urllib.request

port, n, out, jit = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3], float(sys.argv[4])

for _ in range(200):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
        break
    except OSError:
        time.sleep(0.05)

bodies = []
for _ in range(n):
    if jit > 0:
        time.sleep(random.uniform(0, jit) / 1000.0)
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=30) as r:
        bodies.append(r.read().decode().strip())

with open(out, "w") as f:
    f.write("\n".join(bodies) + "\n")
print(f"{len(bodies)} verzoeken naar {out}")
