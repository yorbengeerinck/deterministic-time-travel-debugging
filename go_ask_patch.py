"""Voegt aan een kopie van replay.py logging toe van elke eigenaarsvraag (owner_next). Gebruik: python3 go_ask_patch.py PAD"""
import ast
import sys

path = sys.argv[1]
src = open(path).read()
old = "        end = time.monotonic() + (2.0 if self.expect else 0)\n"
assert src.count(old) == 1
new = old + '        open("go_dbg_labels.log", "a").write("ASK %.6f out=%s\\n" % (time.monotonic(), out_port))\n'
src = src.replace(old, new)
ast.parse(src)
open(path, "w").write(src)
print("ASK_OK")
