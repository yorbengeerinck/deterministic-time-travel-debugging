"""Real service for the overhead measurement: HTTP server with work per request.

Per GET: SHA-256 over 512 KB (that is the work), then an answer of 4 KB.
Usage: python3 svc_http.py PORT
"""
import hashlib
import http.server
import sys

PAYLOAD = b"x" * 4096
BLOB = b"y" * 262144  # 256 KB, twee keer gehasht per verzoek


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        h = hashlib.sha256()
        h.update(BLOB)
        h.update(BLOB)
        self.send_response(200)
        self.send_header("Content-Length", str(len(PAYLOAD)))
        self.end_headers()
        self.wfile.write(PAYLOAD)

    def log_message(self, *args):
        pass  # no log lines per request: they would pollute the measurement


if __name__ == "__main__":
    port = int(sys.argv[1])
    print(f"PIDS service={__import__('os').getpid()} port={port}", flush=True)
    http.server.HTTPServer(("0.0.0.0", port), Handler).serve_forever()
