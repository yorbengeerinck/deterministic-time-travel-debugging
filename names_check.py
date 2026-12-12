"""Controle: volgt de recorder precies de gevraagde procesnamen (-p, ook met *) en meldt hij wat hij zag?

Op een Linux-VM in /root/replay, als root: python3 names_check.py
"""
import signal
import subprocess
import sys
import time

from recfile import read_bin

# een service die zichzelf hernoemt en dan met zichzelf praat
SERVICE = """
import socket
open('/proc/self/comm', 'w').write('mijnsvc')
s = socket.create_server(('127.0.0.1', 0))
c = socket.create_connection(s.getsockname())
a, _ = s.accept()
c.sendall(b'hallo')
a.recv(5)
"""

failed = False
for args, expected in ((["-p", "mijnsvc"], True), (["-p", "mijn*"], True), (["-p", "mijn"], False), ([], False)):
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
    # het proces is al weg voor de recorder zijn naam leest mag niet: dan staat er "?"
    named = "opgenomen: mijnsvc:" in report or "opgenomen: ?:" in report
    ok = got == expected and (named if expected else "mijnsvc" not in report)
    failed |= not ok
    print(args or "(standaard)", "ok" if ok else f"FOUT: opgenomen={got}, verslag={report!r}")

bad = subprocess.run(["./recorder", "-p", "veel-te-lange-procesnaam", "names.bin"], capture_output=True, text=True)
ok = bad.returncode != 0 and "ongeldige procesnaam" in bad.stderr
failed |= not ok
print("te lange naam", "ok" if ok else f"FOUT: {bad.returncode} {bad.stderr!r}")
sys.exit(1 if failed else 0)
