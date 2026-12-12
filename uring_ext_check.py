"""Controle io_uring accept en connect (stap 1 van de uitbreiding).

Twee scenario's, elk met eigen opname:
  acc: uring_ext_acc accepteert via io_uring (IORING_OP_ACCEPT); de client is Python.
       Verwacht inkomend: recv "hallo", send "ok:hallo".
  con: uring_ext_con maakt de socket en verbindt via io_uring (IORING_OP_SOCKET, IORING_OP_CONNECT).
       De server is Python. Verwacht uitgaand: send "hallo", recv "ok:hallo".

Op de VM, als root, in de werkmap met recorder, uring_ext_acc, uring_ext_con, recfile.py en replay.py:
  python3 uring_ext_check.py
"""
import signal
import socket
import subprocess
import sys
import time

from recfile import read_bin
from replay import sessions_of

PORT_ACC, PORT_CON_SRV = 8401, 8403


def opname(name, bestand, speel):
    rec = subprocess.Popen(["./recorder", "-p", name, bestand], stderr=subprocess.DEVNULL)
    try:
        time.sleep(2)
        pid, antwoord = speel()
        time.sleep(0.5)
    finally:
        rec.send_signal(signal.SIGINT)
        rec.wait()
    events = read_bin(bestand)
    sess = sessions_of(events, pid)
    got = {x["dir"]: [(k, d) for k, d, _ in x["segs"]] for x in sess}
    return got, antwoord


def speel_acc():
    svc = subprocess.Popen(["./uring_ext_acc", str(PORT_ACC)])
    try:
        time.sleep(1)
        c = socket.create_connection(("127.0.0.1", PORT_ACC))
        c.sendall(b"hallo")
        antwoord = c.recv(100)
        c.close()
        time.sleep(0.5)
    finally:
        svc.kill()
        svc.wait()
    return svc.pid, antwoord


def speel_con():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", PORT_CON_SRV))
    srv.listen(4)
    cli = subprocess.Popen(["./uring_ext_con", str(PORT_CON_SRV)], stdout=subprocess.PIPE)
    conn, _ = srv.accept()
    ontvangen = conn.recv(100)
    conn.sendall(b"ok:" + ontvangen)
    conn.close()
    srv.close()
    uit, _ = cli.communicate(timeout=10)
    return cli.pid, uit


def alle_inkomend(name, bestand, speel):
    """Alle verbindingen van het proces, niet alleen de laatste (multishot accepteert er meerdere)."""
    rec = subprocess.Popen(["./recorder", "-p", name, bestand], stderr=subprocess.DEVNULL)
    try:
        time.sleep(2)
        pid, antwoorden = speel()
        time.sleep(0.5)
    finally:
        rec.send_signal(signal.SIGINT)
        rec.wait()
    sess = sessions_of(read_bin(bestand), pid)
    return sorted([(k, d) for k, d, _ in x["segs"]] for x in sess if x["dir"] == "in"), antwoorden


def speel_macc():
    svc = subprocess.Popen(["./uring_ext_macc", str(PORT_MACC)])
    try:
        time.sleep(1)
        a = socket.create_connection(("127.0.0.1", PORT_MACC))
        b = socket.create_connection(("127.0.0.1", PORT_MACC))  # gelijktijdig: twee fd's uit één multishot-SQE
        a.sendall(b"alfa")
        b.sendall(b"bravo")
        antwoorden = [a.recv(100), b.recv(100)]
        a.close()
        b.close()
        c = socket.create_connection(("127.0.0.1", PORT_MACC))  # daarna een derde, uit dezelfde SQE
        c.sendall(b"charlie")
        antwoorden.append(c.recv(100))
        c.close()
        time.sleep(0.5)
    finally:
        svc.kill()
        svc.wait()
    return svc.pid, antwoorden


def speel_buf():
    svc = subprocess.Popen(["./uring_ext_buf", str(PORT_BUF)])
    antwoorden = []
    try:
        time.sleep(1)
        for woord in (b"hallo", b"wereld", b"drie"):  # drie verzoeken: de buffer-id wisselt, en de bytes moeten kloppen
            c = socket.create_connection(("127.0.0.1", PORT_BUF))
            c.sendall(woord)
            antwoorden.append(c.recv(100))
            c.close()
        time.sleep(0.5)
    finally:
        svc.kill()
        svc.wait()
    return svc.pid, antwoorden


def speel_mrecv():
    svc = subprocess.Popen(["./uring_ext_mrecv", str(PORT_MREC)])
    antwoorden = []
    try:
        time.sleep(1)
        c = socket.create_connection(("127.0.0.1", PORT_MREC))
        for woord in (b"alfa", b"bravo"):  # één verbinding, één multishot-SQE: elk bericht is een completion
            c.sendall(woord)
            antwoorden.append(c.recv(100))
        c.close()
        time.sleep(0.5)
    finally:
        svc.kill()
        svc.wait()
    return svc.pid, antwoorden


PORT_MREC = 8414
VERWACHT_MREC = [[("recv", b"alfa"), ("send", b"ok:alfa"), ("recv", b"bravo"), ("send", b"ok:bravo")]]
PORT_BUF = 8408
VERWACHT_BUF = sorted([[("recv", b"hallo"), ("send", b"ok:hallo")],
                       [("recv", b"wereld"), ("send", b"ok:wereld")],
                       [("recv", b"drie"), ("send", b"ok:drie")]])
PORT_MACC = 8404
VERWACHT_MACC = sorted([[("recv", b"alfa"), ("send", b"ok:alfa")],
                        [("recv", b"bravo"), ("send", b"ok:bravo")],
                        [("recv", b"charlie"), ("send", b"ok:charlie")]])


def main():
    kies = sys.argv[1:] or ["acc", "con", "macc", "buf", "mrecv"]
    ok = True
    if "acc" in kies:
        got, antwoord = opname("uring_ext_acc", "ue_acc.bin", speel_acc)
        goed = got.get("in") == [("recv", b"hallo"), ("send", b"ok:hallo")]
        print("accept (in):", "ok" if goed else f"FOUT: {got}", "| antwoord client:", antwoord)
        ok &= goed
    if "con" in kies:
        got, uit = opname("uring_ext_con", "ue_con.bin", speel_con)
        goed = got.get("out") == [("send", b"hallo"), ("recv", b"ok:hallo")]
        print("connect (out):", "ok" if goed else f"FOUT: {got}", "| programma:", uit.decode().strip())
        ok &= goed
    if "macc" in kies:
        got, antwoorden = alle_inkomend("uring_ext_macc", "ue_macc.bin", speel_macc)
        goed = got == VERWACHT_MACC
        print("multishot accept (in):", "ok" if goed else f"FOUT: {got}", "| antwoorden:", antwoorden)
        ok &= goed
    if "buf" in kies:
        got, antwoorden = alle_inkomend("uring_ext_buf", "ue_buf.bin", speel_buf)
        goed = got == VERWACHT_BUF
        print("buffergroep (in):", "ok" if goed else f"FOUT: {got}", "| antwoorden:", antwoorden)
        ok &= goed
    if "mrecv" in kies:
        got, antwoorden = alle_inkomend("uring_ext_mrecv", "ue_mrecv.bin", speel_mrecv)
        goed = got == VERWACHT_MREC
        print("multishot recv (in):", "ok" if goed else f"FOUT: {got}", "| antwoorden:", antwoorden)
        ok &= goed
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
