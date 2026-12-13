"""Same race as race_app.py, but with PostgreSQL as dependency (binary protocol, through psycopg2).

Usage: DEP_PORT=5499 python3 race_pg.py PORT
"""
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import psycopg2

db = psycopg2.connect(host="127.0.0.1", port=int(os.environ.get("DEP_PORT", 5499)), user="postgres",
                      dbname="postgres", sslmode=os.environ.get("DEP_SSL", "disable"), gssencmode="disable")
db.autocommit = True


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        with db.cursor() as cur:
            cur.execute("SELECT n FROM stock")
            stock = cur.fetchone()[0]
            body = b"sold-out"
            if stock > 0:
                time.sleep(0.005)  # deliberate window: the other service now reads the same value
                cur.execute("UPDATE stock SET n = %s", (stock - 1,))
                body = b"ok"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


HTTPServer(("0.0.0.0", int(sys.argv[1])), Handler).serve_forever()
