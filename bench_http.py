"""Client voor de service-meting: N verzoeken, elk op een nieuwe verbinding. Print de totale tijd in ms.

Gebruik: python3 bench_http.py HOST PORT N
"""
import http.client
import sys
import time

host, port, n = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
t0 = time.monotonic_ns()
for _ in range(n):
    c = http.client.HTTPConnection(host, port, timeout=30)
    c.request("GET", "/")
    r = c.getresponse()
    r.read()
    c.close()
print(round((time.monotonic_ns() - t0) / 1e6, 1))
