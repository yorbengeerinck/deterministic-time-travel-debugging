"""Check: does the recorder also capture writev/readv/sendmsg/recvmsg, with the right bytes?

On a Linux VM in /root/replay: python3 iov_check.py
"""
import os
import signal
import socket
import subprocess
import sys
import time

from recfile import read_bin
from replay import sessions_of

PARTS = [b"aaaa-", b"bbbbbbbb-", b"cc"]
WHOLE = b"".join(PARTS)


def buffers():
    return [bytearray(len(p)) for p in PARTS]


rec = subprocess.Popen(["./recorder", "iov.bin"], stderr=subprocess.DEVNULL)
try:
    time.sleep(2)
    srv = socket.create_server(("127.0.0.1", 0))
    c = socket.create_connection(srv.getsockname())
    s, _ = srv.accept()
    os.writev(c.fileno(), PARTS)
    time.sleep(0.1)
    os.readv(s.fileno(), buffers())
    s.sendmsg(PARTS)
    time.sleep(0.1)
    c.recvmsg_into(buffers())
    c.close()
    s.close()
    time.sleep(0.5)
finally:
    rec.send_signal(signal.SIGINT)
    rec.wait()

sess = sessions_of(read_bin("iov.bin"), os.getpid())
got = {x["dir"]: [(k, d) for k, d, _ in x["segs"]] for x in sess}
want = {"out": [("send", WHOLE), ("recv", WHOLE)], "in": [("recv", WHOLE), ("send", WHOLE)]}
for side in want:
    print(side, "ok" if got.get(side) == want[side] else f"FOUT: {got.get(side)}")
sys.exit(0 if got == want else 1)
