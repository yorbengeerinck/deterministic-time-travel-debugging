"""Zelfde race als race_app.py, maar met memcached als afhankelijkheid (rauw tekstprotocol).

Gebruik: DEP_PORT=11211 python3 race_mc.py PORT   (THREADED=1: threads, een verbinding per verzoek)
"""
import os
import socket
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer

THREADED = bool(os.environ.get("THREADED"))


def connect():
    return socket.create_connection(("127.0.0.1", int(os.environ.get("DEP_PORT", 11211)))).makefile("rwb")


shared = None if THREADED else connect()


def get(f):
    f.write(b"get stock\r\n")
    f.flush()
    f.readline()  # VALUE stock 0 <len>
    value = int(f.readline())
    f.readline()  # END
    return value


def put(f, value):
    data = str(value).encode()
    f.write(b"set stock 0 0 %d\r\n%s\r\n" % (len(data), data))
    f.flush()
    f.readline()  # STORED


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        f = connect() if THREADED else shared
        stock = get(f)
        body = b"sold-out"
        if stock > 0:
            time.sleep(0.005)  # bewust venster: de andere service leest nu dezelfde waarde
            put(f, stock - 1)
            body = b"ok"
        if THREADED:
            f.close()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


(ThreadingHTTPServer if THREADED else HTTPServer)(("0.0.0.0", int(sys.argv[1])), Handler).serve_forever()
