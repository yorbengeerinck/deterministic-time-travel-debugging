"""Race demo: two services (A and B) sell tickets from the same stock in Redis.

Bug (deliberate): check-then-act without lock. Read the stock, wait a moment, write it back.
If two requests read the stock at the same time, more tickets are sold than there are.
The wait (SLEEP) makes the window large enough to reproduce the race; in production the window
is smaller, but it is the same mistake.

Usage: python3 race_app.py PORT   (PREFORK=N: N processes that accept on the same port;
TLS_CERT=pem: HTTPS; REDIS_TLS=1: TLS to Redis)
"""
import http.server
import os
import signal
import ssl
import sys
import time

import redis

SLEEP = 0.005  # deliberately large window for the demo
r = redis.Redis(host=os.environ.get("REDIS_HOST", "127.0.0.1"),
                port=int(os.environ.get("REDIS_PORT", "6379")),  # replay: stub port
                **({"ssl": True, "ssl_cert_reqs": "none"} if os.environ.get("REDIS_TLS") else {}))


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        stock = int(r.get("stock") or 0)  # 1. read the stock
        if stock > 0:
            time.sleep(SLEEP)              # 2. the other request now reads the same value
            r.set("stock", stock - 1)     # 3. write back, without lock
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
    # by default one request at a time per service (then each service is deterministic on its own; the race is
    # between A and B). THREADED=1: several threads and a connection pool, to test replay --match content.
    server = http.server.ThreadingHTTPServer if os.environ.get("THREADED") == "1" else http.server.HTTPServer
    httpd = server(("0.0.0.0", port), Handler)
    if os.environ.get("TLS_CERT"):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(os.environ["TLS_CERT"])
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
    kids = []
    for _ in range(int(os.environ.get("PREFORK", 1)) - 1):  # like gunicorn: fork after binding
        pid = os.fork()
        if pid == 0:
            kids = []
            break
        kids.append(pid)
    if kids:
        signal.signal(signal.SIGTERM, lambda *_: ([os.kill(k, signal.SIGTERM) for k in kids], sys.exit(0)))
    httpd.serve_forever()
