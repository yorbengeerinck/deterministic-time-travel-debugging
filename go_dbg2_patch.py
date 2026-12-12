"""Scherpere logging op een kopie van replay.py: per eigenaarsvraag de wachtrij en de koppelingsstatus, plus ontkoppelingen.
Gebruik: python3 go_dbg2_patch.py PAD  (PAD is een kopie van replay.py)."""
import ast
import sys

path = sys.argv[1]
src = open(path).read()


def rep(old, new):
    global src
    assert src.count(old) == 1, old[:70]
    src = src.replace(old, new)


LOG = 'open("go_dbg2.log", "a").write('

# 1. labels loggen (ontvangst)
rep(
    '            if len(parts) >= 5 and parts[0] == b"DTRTAG":\n',
    '            if len(parts) >= 5 and parts[0] == b"DTRTAG":\n'
    '                ' + LOG + '"LABEL %.6f out=%s client=%s\\n" % (time.monotonic(), parts[2].decode(), parts[4].decode()))\n',
)

# 2. koppelen en ontkoppelen loggen
rep(
    "            self.inbound[client_port] = start\n",
    "            self.inbound[client_port] = start\n"
    '        ' + LOG + '"BIND %.6f client=%s\\n" % (time.monotonic(), client_port))\n',
)
rep(
    "            if self.inbound.get(client_port) == start:\n                del self.inbound[client_port]\n",
    "            if self.inbound.get(client_port) == start:\n                del self.inbound[client_port]\n"
    '                ' + LOG + '"UNBIND %.6f client=%s\\n" % (time.monotonic(), client_port))\n',
)

# 3. owner_next: origineel gedrag (pop bij eerste label), maar loggen van de wachtrij en de status
rep(
    """        end = time.monotonic() + (2.0 if self.expect else 0)
        while True:
            with self.lock:
                queue = self.out.get(out_port)
                if queue:
                    return self.inbound.get(queue.popleft())
            if time.monotonic() >= end:
                return None
            time.sleep(0.001)
""",
    """        end = time.monotonic() + (2.0 if self.expect else 0)
        logged = False
        while True:
            with self.lock:
                queue = self.out.get(out_port)
                if not logged:
                    snap = [(c, c in self.inbound) for c in list(queue)[:4]] if queue else []
                    """ + LOG + '"ASK %.6f out=%s wachtrij=%s\\n" % (time.monotonic(), out_port, snap))\n'
    + """                    logged = True
                if queue:
                    head = queue.popleft()
                    owner = self.inbound.get(head)
                    if owner is None:
                        """ + LOG + '"STALE %.6f out=%s client=%s\\n" % (time.monotonic(), out_port, head))\n'
    + """                    return owner
            if time.monotonic() >= end:
                return None
            time.sleep(0.001)
""",
)

ast.parse(src)
open(path, "w").write(src)
print("DBG2_OK")
