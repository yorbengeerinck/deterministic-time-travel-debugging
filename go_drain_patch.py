"""Fix voor replay.py: de labelontvanger (Tags.listen) is een thread die achterloopt als de replay druk is. Daardoor
komen labels pas binnen nadat de eigenaarsvraag al gesteld is en blijft die vraag wachten. Oplossing: bij elke vraag
eerst de socket leegtrekken (MSG_DONTWAIT), zodat alles wat al in de kernelbuffer ligt meteen verwerkt wordt.
Gebruik: python3 go_drain_patch.py PAD (PAD is een kopie van replay.py)."""
import ast
import sys

path = sys.argv[1]
src = open(path).read()


def rep(old, new):
    global src
    assert src.count(old) == 1, old[:70]
    src = src.replace(old, new)


# 1. een methode om de socket leeg te trekken, naast listen()
rep(
    "    def listen(self):\n",
    "    def drain(self):\n"
    "        \"\"\"Verwerk labels die al in de kernelbuffer liggen (go_: de listen-thread loopt soms achter).\"\"\"\n"
    "        while True:\n"
    "            try:\n"
    "                parts = self.sock.recv(4096, socket.MSG_DONTWAIT).split()\n"
    "            except OSError:\n"
    "                return\n"
    "            if len(parts) >= 5 and parts[0] == b\"DTRTAG\":\n"
    "                with self.lock:\n"
    "                    self.out.setdefault(int(parts[2]), collections.deque()).append(int(parts[4]))\n"
    "\n"
    "    def listen(self):\n",
)

# 2. bij elke eigenaarsvraag eerst leegtrekken
rep(
    "        end = time.monotonic() + (2.0 if self.expect else 0)\n        while True:\n",
    "        self.drain()\n"
    "        end = time.monotonic() + (2.0 if self.expect else 0)\n        while True:\n"
    "            self.drain()\n",
)

ast.parse(src)
open(path, "w").write(src)
print("DRAIN_OK")
