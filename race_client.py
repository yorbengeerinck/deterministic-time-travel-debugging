"""Client voor de race-demo: N tegelijke koopverzoeken, verdeeld over services A en B.

Gebruik: python3 race_client.py N HOST_A:PORT_A HOST_B:PORT_B
CLIENT_TLS=1: de services spreken HTTPS (testcertificaat, niet gecontroleerd).
Print het aantal verkochte tickets en het aantal 'sold-out'-antwoorden.
"""
import http.client
import os
import ssl
import sys
import threading

n = int(sys.argv[1])
targets = [t.split(":") for t in sys.argv[2:4]]
results = []
lock = threading.Lock()


def buy(i):
    host, port = targets[i % 2]
    if os.environ.get("CLIENT_TLS"):
        c = http.client.HTTPSConnection(host, int(port), timeout=30, context=ssl._create_unverified_context())
    else:
        c = http.client.HTTPConnection(host, int(port), timeout=30)
    c.request("GET", "/")
    body = c.getresponse().read().decode()
    c.close()
    with lock:
        results.append(body)


threads = [threading.Thread(target=buy, args=(i,)) for i in range(n)]
for t in threads:
    t.start()
for t in threads:
    t.join()

ok = results.count("ok")
print(f"verkocht: {ok}, sold-out: {results.count('sold-out')}, aanvragen: {n}")
