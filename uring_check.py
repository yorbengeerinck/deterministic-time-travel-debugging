"""Controle: legt de recorder io_uring-verzoeken vast (RECV en SEND), met de juiste bytes en de juiste socket?

Op een Linux-VM in /root/replay, als root: python3 uring_check.py
"""
import os
import signal
import socket
import subprocess
import sys
import time

from recfile import read_bin
from replay import sessions_of

rec = subprocess.Popen(["./recorder", "-p", "uring_echo", "uring.bin"], stderr=subprocess.DEVNULL)
svc = None
try:
    time.sleep(2)
    port = 19041
    svc = subprocess.Popen(["./uring_echo", str(port)])
    time.sleep(1)
    c = socket.create_connection(("127.0.0.1", port))
    c.sendall(b"hallo")
    answer = c.recv(100)
    c.close()
    time.sleep(0.5)
finally:
    if svc:
        svc.kill()
    rec.send_signal(signal.SIGINT)
    rec.wait()

print("antwoord:", answer)
events = read_bin("uring.bin")
sess = sessions_of(events, svc.pid)
got = {x["dir"]: [(k, d) for k, d, _ in x["segs"]] for x in sess}
want_in = [("recv", b"hallo"), ("send", b"ok:hallo")]
ok = got.get("in") == want_in
print("io_uring inkomend", "ok" if ok else f"FOUT: {got}")
sys.exit(0 if ok else 1)
