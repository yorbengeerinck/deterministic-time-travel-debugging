"""Controle van de klokshim:
- krijgt elke thread en elk kindproces de klok van het verzoek dat het las, ook als ze overlappen?
- bewaart de shim bij de opname wat de service las, en krijgt de service die waarden in volgorde terug?
- blijven de kloklezingen van OpenSSL zelf buiten beeld?

Op een Linux-VM in /root/replay: python3 clock_check.py
"""
import os
import socket
import subprocess
import sys

from recfile import HDR, clock_records
from replay import Clock

# leest een verzoek, wacht tot alle verzoeken binnen zijn, en antwoordt met "zijn" tijd
SERVICE = """
import os, socket, sys, threading, time
s = socket.create_server(('127.0.0.1', 0))
print(s.getsockname()[1], flush=True)
def handle(c):
    c.recv(10)
    time.sleep(0.5)
    c.sendall(str(int(time.time())).encode())
    c.close()
while True:
    c, _ = s.accept()
    if sys.argv[1] == 'thread':
        threading.Thread(target=handle, args=(c,)).start()
    elif os.fork() == 0:
        handle(c); os._exit(0)
    else:
        c.close()
"""

subprocess.run(["gcc", "-O2", "-Wall", "-shared", "-fPIC", "-o", "replay_clock.so", "replay_clock.c", "-ldl"],
               check=True)
failed = False
for mode in ("thread", "fork"):
    clock = Clock(0)
    env = dict(os.environ, LD_PRELOAD=os.path.abspath("replay_clock.so"), REPLAY_CLOCK_FILE=clock.path)
    svc = subprocess.Popen([sys.executable, "-c", SERVICE, mode], env=env, stdout=subprocess.PIPE, text=True)
    try:
        port = int(svc.stdout.readline())
        clients = []
        for i in range(3):
            c = socket.create_connection(("127.0.0.1", port), timeout=5)
            want = 1000 + 100 * i
            clock.set_tai(want * 10**9, c.getsockname()[1])
            c.sendall(b"hallo")
            clients.append((c, want))
        got = [(want, int(c.recv(20))) for c, want in clients]
    finally:
        svc.kill()
    ok = all(a == b for a, b in got)
    failed |= not ok
    print(mode, "ok" if ok else f"FOUT (verwacht, gekregen): {got}")

# opnemen en afspelen: twee kloklezingen per verzoek, via Python (clock_gettime) en rechtstreeks time() uit libc
TWICE = """
import ctypes, socket, time
libc = ctypes.CDLL(None)
libc.time.restype = ctypes.c_long
s = socket.create_server(('127.0.0.1', 0))
print(s.getsockname()[1], flush=True)
while True:
    c, _ = s.accept()
    c.recv(10)
    a = int(time.time())
    time.sleep(1.1)
    c.sendall(f'{a} {libc.time(None)}'.encode())
    c.close()
"""


def ask(env, prepare):
    svc = subprocess.Popen([sys.executable, "-c", TWICE], env=env, stdout=subprocess.PIPE, text=True)
    try:
        c = socket.create_connection(("127.0.0.1", int(svc.stdout.readline())), timeout=10)
        prepare(c.getsockname()[1])
        c.sendall(b"hallo")
        return [int(x) for x in c.recv(100).split()]
    finally:
        svc.kill()
        svc.wait()


shim = os.path.abspath("replay_clock.so")
if os.path.exists("check.clock"):
    os.remove("check.clock")
live = ask(dict(os.environ, LD_PRELOAD=shim, RECORD_CLOCK_FILE=os.path.abspath("check.clock")), lambda port: None)
raw = clock_records("check.clock")
# kop: tai, pid, tid, fd, soort, lengte (= de gelezen waarde), ...
seen = [h[5] for h in (HDR.unpack_from(raw, i) for i in range(0, len(raw), HDR.size)) if h[4] == 9]
seconds = [v // 10**9 for v in seen]
ok = live[1] > live[0] and live[0] in seconds and live[1] in seconds
failed |= not ok
print("opnemen", "ok" if ok else f"FOUT: antwoord {live}, bewaard {seconds}")

clock = Clock(0)
got = ask(dict(os.environ, LD_PRELOAD=shim, REPLAY_CLOCK_FILE=clock.path),
          lambda port: clock.set_tai(9 * 10**12, port, [1000 * 10**9, 2000 * 10**9]))
ok = got == [1000, 2000]
failed |= not ok
print("afspelen in volgorde", "ok" if ok else f"FOUT: {got}")

# OpenSSL leest zelf de tijd (hier: het tijdstip in een nieuwe sessie); dat mag niet bewaard worden
OPENSSL = """
import ctypes
lib = ctypes.CDLL('libssl.so.3')
lib.SSL_SESSION_new.restype = ctypes.c_void_p
lib.SSL_SESSION_get_time.argtypes = [ctypes.c_void_p]
lib.SSL_SESSION_get_time.restype = ctypes.c_long
lib.SSL_SESSION_new()
for _ in range(200):
    lib.SSL_SESSION_new()
"""
counts = []
for code in ("pass", "import ctypes; ctypes.CDLL('libssl.so.3')", OPENSSL):
    if os.path.exists("check.clock"):
        os.remove("check.clock")
    subprocess.run([sys.executable, "-c", code], env=dict(os.environ, LD_PRELOAD=shim,
                   RECORD_CLOCK_FILE=os.path.abspath("check.clock")), check=True)
    counts.append(len(clock_records("check.clock")) // HDR.size)
ok = counts[2] - counts[1] < 20  # 200 nieuwe sessies, en toch nauwelijks extra lezingen
failed |= not ok
print("openssl telt niet mee", "ok" if ok else f"FOUT: lezingen {counts}")
sys.exit(1 if failed else 0)
