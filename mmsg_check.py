"""Controle: legt de recorder sendmmsg/recvmmsg vast, met de juiste bytes?

Op een Linux-VM in /root/replay, als root: python3 mmsg_check.py
recvmmsg gebruikt MSG_DONTWAIT, zodat de test nooit blijft hangen.
"""
import ctypes
import os
import signal
import socket
import subprocess
import sys
import time

from recfile import read_bin
from replay import sessions_of

# argument N: N berichten (standaard 3); meer dan MAX_MSGS in de recorder test de grens
COUNT = int(sys.argv[1]) if len(sys.argv) > 1 else 3
MSGS = [b"aaaa-", b"bbbbbbbb-", b"cc"] if COUNT == 3 else [b"%03d-" % i for i in range(COUNT)]
WHOLE = b"".join(MSGS)
MSG_DONTWAIT = 0x40


class IOV(ctypes.Structure):
    _fields_ = [("base", ctypes.c_void_p), ("len", ctypes.c_size_t)]


class MSGHDR(ctypes.Structure):
    _fields_ = [("name", ctypes.c_void_p), ("namelen", ctypes.c_uint32), ("iov", ctypes.POINTER(IOV)),
                ("iovlen", ctypes.c_size_t), ("control", ctypes.c_void_p), ("controllen", ctypes.c_size_t),
                ("flags", ctypes.c_int)]


class MMSG(ctypes.Structure):
    _fields_ = [("hdr", MSGHDR), ("len", ctypes.c_uint)]


def batch(bufs):
    iovs = (IOV * len(bufs))(*[IOV(ctypes.cast(b, ctypes.c_void_p), ctypes.sizeof(b)) for b in bufs])
    mm = (MMSG * len(bufs))()
    for i in range(len(bufs)):
        mm[i].hdr.iov = ctypes.pointer(iovs[i])
        mm[i].hdr.iovlen = 1
    return mm


libc = ctypes.CDLL(None, use_errno=True)
rec = subprocess.Popen(["./recorder", "mmsg.bin"], stderr=subprocess.DEVNULL)
try:
    time.sleep(2)
    srv = socket.create_server(("127.0.0.1", 0))
    c = socket.create_connection(srv.getsockname())
    s, _ = srv.accept()
    out = batch([ctypes.create_string_buffer(m, len(m)) for m in MSGS])
    sent = libc.sendmmsg(c.fileno(), out, len(MSGS), 0)
    time.sleep(0.1)
    inbuf = batch([ctypes.create_string_buffer(64) for _ in MSGS])
    got = libc.recvmmsg(s.fileno(), inbuf, len(MSGS), MSG_DONTWAIT, None)
    time.sleep(0.5)
finally:
    rec.send_signal(signal.SIGINT)
    rec.wait()

print(f"sendmmsg verstuurde {sent} berichten, recvmmsg ontving {got}")
sess = sessions_of(read_bin("mmsg.bin"), os.getpid())
print("opname compleet:", all(x["complete"] for x in sess if x["dir"] == "out"))
sent_bytes = b"".join(d for x in sess if x["dir"] == "out" for k, d, _ in x["segs"] if k == "send")
recv_bytes = b"".join(d for x in sess if x["dir"] == "in" for k, d, _ in x["segs"] if k == "recv")
ok = sent == len(MSGS) and sent_bytes == WHOLE and recv_bytes == WHOLE[:len(recv_bytes)] and recv_bytes
print("sendmmsg/recvmmsg", "ok" if ok else f"FOUT: verstuurd {sent_bytes!r}, ontvangen {recv_bytes!r}")
sys.exit(0 if ok else 1)
