#!/usr/bin/env python3
# Sequential TLS client for the bg service: N requests over HTTPS (test certificate, not verified).
# Usage: python3 client_tls.py PORT N OUTPUT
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
    time.sleep(0.02)  # requests spread over the background ticks
    with urllib.request.urlopen(f"https://127.0.0.1:{port}/", timeout=30, context=ctx) as r:
        bodies.append(r.read().decode().strip())
open(out, "w").write("\n".join(bodies) + "\n")
print(f"{n} TLS requests to {out}")
