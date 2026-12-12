"""Race-demo: twee services (A en B) verkopen tickets uit dezelfde voorraad in Redis.

Bug (bewust): check-then-act zonder lock. Lees voorraad, wacht heel even, schrijf terug.
Als twee verzoeken tegelijk de voorraad lezen, worden er meer tickets verkocht dan er zijn.
De wachttijd (SLEEP) maakt het venster groot genoeg om de race reproduceerbaar te maken; in productie is
dat venster kleiner, maar dezelfde fout.

Gebruik: python3 race_app.py PORT   (PREFORK=N: N processen die op dezelfde poort accepteren;
TLS_CERT=pem: HTTPS; REDIS_TLS=1: TLS naar Redis)
"""
import http.server
import os
import signal
import ssl
import sys
import time

import redis

SLEEP = 0.005  # bewust groot venster voor de demo
r = redis.Redis(host=os.environ.get("REDIS_HOST", "127.0.0.1"),
                port=int(os.environ.get("REDIS_PORT", "6379")),  # replay: stub-poort
                **({"ssl": True, "ssl_cert_reqs": "none"} if os.environ.get("REDIS_TLS") else {}))


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        stock = int(r.get("stock") or 0)  # 1. lees de voorraad
        if stock > 0:
            time.sleep(SLEEP)              # 2. het andere verzoek leest nu dezelfde waarde
            r.set("stock", stock - 1)     # 3. schrijf terug, zonder lock
            body = b"ok"
        else:
            body = b"sold-out"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    port = int(sys.argv[1])
    print(f"PIDS service={os.getpid()} port={port}", flush=True)
    # standaard één verzoek tegelijk per service (dan is elke service op zichzelf deterministisch; de race zit
    # tussen A en B). THREADED=1: meerdere threads en een connection pool, om replay --match inhoud te testen.
    server = http.server.ThreadingHTTPServer if os.environ.get("THREADED") == "1" else http.server.HTTPServer
    httpd = server(("0.0.0.0", port), Handler)
    if os.environ.get("TLS_CERT"):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(os.environ["TLS_CERT"])
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
    kids = []
    for _ in range(int(os.environ.get("PREFORK", 1)) - 1):  # zoals gunicorn: forken na het binden
        pid = os.fork()
        if pid == 0:
            kids = []
            break
        kids.append(pid)
    if kids:
        signal.signal(signal.SIGTERM, lambda *_: ([os.kill(k, signal.SIGTERM) for k in kids], sys.exit(0)))
    httpd.serve_forever()
