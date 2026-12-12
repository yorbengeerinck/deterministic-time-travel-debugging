"""Patch een kopie van replay.py (go_replay.py): (1) label pas verbruiken als de clientverbinding gekoppeld is,
(2) loggen van labels, koppelingen en gemiste eigenaren naar go_dbg_labels.log. Gebruik: python3 go_dbg_patch.py go_replay.py
"""
import ast
import sys

path = sys.argv[1]
src = open(path).read()

LOG = 'open("go_dbg_labels.log", "a").write('

def rep(old, new):
    global src
    assert src.count(old) == 1, old[:60]
    src = src.replace(old, new)

rep(
    '            if len(parts) >= 5 and parts[0] == b"DTRTAG":\n',
    '            if len(parts) >= 5 and parts[0] == b"DTRTAG":\n'
    '                ' + LOG + '"LABEL %.6f out=%s client=%s\\n" % (time.monotonic(), parts[2].decode(), parts[4].decode()))\n',
)
rep(
    "            self.inbound[client_port] = start\n",
    "            self.inbound[client_port] = start\n"
    '        ' + LOG + '"BIND %.6f client=%s\\n" % (time.monotonic(), client_port))\n',
)
rep(
    """            with self.lock:
                queue = self.out.get(out_port)
                if queue:
                    return self.inbound.get(queue.popleft())
            if time.monotonic() >= end:
                return None
""",
    """            with self.lock:
                queue = self.out.get(out_port)
                # go_: alleen een label verbruiken als de clientverbinding al gekoppeld is
                if queue and queue[0] in self.inbound:
                    return self.inbound[queue.popleft()]
            if time.monotonic() >= end:
                with self.lock:
                    queue = self.out.get(out_port)
                    if queue:
                        return self.inbound.get(queue.popleft())
                    """ + LOG + '"MISS %.6f out=%s queue_leeg=%s\\n" % (time.monotonic(), out_port, queue is None))\n'
    + "                return None\n",
)
ast.parse(src)
open(path, "w").write(src)
print("PATCH_OK")
