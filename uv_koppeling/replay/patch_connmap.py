"""Route 1: verzoeken aan een afhankelijkheid op de verbinding toewijzen, niet op de klant.

Een pool-verbinding doet altijd één verzoek tegelijk, dus het k-de verzoek op de i-de uitgaande verbinding is in de
opname altijd hetzelfde verzoek. De i-de verbinding die de replay ontvangt is de i-de uit de opname (verbindingen
worden bij het opstarten in dezelfde volgorde gemaakt). Geen klant-attributie, geen labels nodig.

Gebruik: python3 patch_connmap.py replay_cluster.py   (past het bestand aan, maakt een .bak)
"""
import shutil
import sys

p = sys.argv[1]
shutil.copy(p, p + ".bak")
s = open(p, encoding="utf-8").read()


def rep(old, new, count=1):
    global s
    assert s.count(old) == count, (s.count(old), old[:60])
    s = s.replace(old, new)


rep("def main():\n", "CONN_INDEX = {}  # (pid, clientpoort) -> nummer van de verbinding in de opname-volgorde\nCONNMAP = False\n\n\ndef main():\n")
rep("    args = ap.parse_args()\n",
    "    args = ap.parse_args()\n    global CONNMAP\n    CONNMAP = args.connmap\n")
rep('    ap.add_argument("--shim"',
    '    ap.add_argument("--connmap", action="store_true", help="verzoeken toewijzen op verbindingsvolgorde, niet op klant")\n'
    '    ap.add_argument("--shim"')
rep("        for s, mine in zip(out, own):\n",
    "        for conn_i, (s, mine) in enumerate(sorted(zip(out, own), key=lambda p: p[0][\"start\"])):\n")
rep('reqs.append((data, reply, tai, mine["segs"][j][2], s.get("owner", {}).get(j)))',
    'reqs.append((data, reply, tai, mine["segs"][j][2], s.get("owner", {}).get(j), conn_i))')
rep('claims = Claims([(r[0], r[1], r[4]) for r in s["reqs"]], s["free"])',
    'claims = Claims([(r[0], r[1], r[5] if CONNMAP else r[4]) for r in s["reqs"]], s["free"])')
rep("        def accept_loop(lsock=lsock, pid=s[\"pid\"], claims=claims, service=s):\n            while True:\n                conn, _ = lsock.accept()\n",
    "        def accept_loop(lsock=lsock, pid=s[\"pid\"], claims=claims, service=s, counter=itertools.count()):\n            while True:\n                conn, _ = lsock.accept()\n                CONN_INDEX[(pid, conn.getpeername()[1])] = next(counter)\n")
rep("            owner_of = lambda: owner_for(port, clock, tags)\n",
    "            owner_of = (lambda: CONN_INDEX.get((pid, port))) if CONNMAP else (lambda: owner_for(port, clock, tags))\n")
open(p, "w", encoding="utf-8").write(s)
print("connmap-patch toegepast")
