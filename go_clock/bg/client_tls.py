#!/usr/bin/env python3
# Sequentiële TLS-client voor de bg-service: N verzoeken via HTTPS (testcertificaat, niet gecontroleerd).
# Gebruik: python3 client_tls.py PORT N UITVOER
import socket
import ssl
import sys
import time
import urllib.request

port, n, out = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
for _ in range(200):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
        break
    except OSError:
        time.sleep(0.05)
ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE
bodies = []
for _ in range(n):
    time.sleep(0.02)  # verzoeken verspreid over de achtergrond-tikken
    with urllib.request.urlopen(f"https://127.0.0.1:{port}/", timeout=30, context=ctx) as r:
        bodies.append(r.read().decode().strip())
open(out, "w").write("\n".join(bodies) + "\n")
print(f"{n} TLS-verzoeken naar {out}")
