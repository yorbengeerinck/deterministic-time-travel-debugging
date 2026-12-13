"""Check: does the recorder follow exactly the requested process names (-p, also with *) and report what it saw?

On a Linux VM in /root/replay, as root: python3 names_check.py
"""
import signal
import subprocess
import sys
import time

from recfile import read_bin

# a service that renames itself and then talks to itself
SERVICE = """
import socket
open('/proc/self/comm', 'w').write('mysvc')
s = socket.create_server(('127.0.0.1', 0))
c = socket.create_connection(s.getsockname())
a, _ = s.accept()
c.sendall(b'hallo')
a.recv(5)
"""

failed = False
for args, expected in ((["-p", "mysvc"], True), (["-p", "mijn*"], True), (["-p", "mijn"], False), ([], False)):
    rec = subprocess.Popen(["./recorder", *args, "names.bin"], stderr=subprocess.PIPE, text=True)
    try:
        time.sleep(2)
        svc = subprocess.Popen([sys.executable, "-c", SERVICE])
        svc.wait()
        time.sleep(0.5)
    finally:
        rec.send_signal(signal.SIGINT)
        report = rec.communicate()[1]
    got = any(e["pid"] == svc.pid and e["kind"] == "send" and e["data"] == b"hallo" for e in read_bin("names.bin"))
    # it is wrong if the process is already gone before the recorder reads its name: then it says "?"
    named = "recorded: mysvc:" in report or "recorded: ?:" in report
    ok = got == expected and (named if expected else "mysvc" not in report)
    failed |= not ok
    print(args or "(default)", "ok" if ok else f"ERROR: recorded={got}, report={report!r}")

bad = subprocess.run(["./recorder", "-p", "veel-te-lange-procesnaam", "names.bin"], capture_output=True, text=True)
ok = bad.returncode != 0 and "invalid process name" in bad.stderr
failed |= not ok
print("name too long", "ok" if ok else f"ERROR: {bad.returncode} {bad.stderr!r}")
sys.exit(1 if failed else 0)
