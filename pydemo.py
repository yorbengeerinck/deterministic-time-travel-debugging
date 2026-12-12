"""Testdienst in Python, server en client als aparte processen (in eigen containers).

Gebruik:
  python3 pydemo.py server PORT CONNS
  python3 pydemo.py client PORT MSGS HOST
"""
import os
import socket
import sys

mode = sys.argv[1]
port = int(sys.argv[2])

if mode == "server":
    conns = int(sys.argv[3])
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", port))
    srv.listen(conns)
    print(f"PIDS server={os.getpid()}", flush=True)
    for _ in range(conns):
        c, _ = srv.accept()
        while c.recv(1024):
            pass
        c.close()
    srv.close()
else:
    msgs = int(sys.argv[3])
    host = sys.argv[4]
    s = socket.create_connection((host, port))
    print(f"PIDS client={os.getpid()}", flush=True)
    for j in range(msgs):
        s.send(f"y bericht {j}".encode())
    s.send(b"x" * 200)
    s.close()
    print(f"klaar: 1 client, {msgs} berichten", flush=True)
