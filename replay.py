"""Protocol-onafhankelijke replay van één service uit een recorder-opname.

De service draait opnieuw; de buitenwereld wordt nagespeeld uit de opname, per verbinding als bytestroom:
- Uitgaande verbindingen (de service maakt een socket): een stub neemt de verbinding aan. Wat de service
  stuurt, wordt vergeleken met de opname; wat de service toen ontving, stuurt de stub terug.
- Inkomende verbindingen (de service accepteert): de replay speelt de client. Wat de service toen ontving,
  wordt gestuurd; wat de service toen stuurde, wordt gelezen en vergeleken.
Opeenvolgende stukken in dezelfde richting worden samengevoegd, zodat het niet uitmaakt hoe de service zijn
bytes over write/send-aanroepen verdeelt. Het protocol (HTTP, Redis, ...) maakt voor de replay niet uit.

Koppelen van uitgaande verbindingen (--match):
- volgorde (standaard): k-de uitgaande verbinding in de replay = k-de in de opname. Streng: elk verschil in
  bytes of volgorde telt. Geschikt voor services die één verzoek tegelijk afhandelen.
- inhoud: elk verzoek krijgt het opgenomen antwoord op datzelfde verzoek, over alle verbindingen heen.
  Identieke verzoeken krijgen hun antwoorden in opnamevolgorde. Geschikt voor services met meerdere threads
  en een connection pool; afwijkingen tellen we aan het eind per verzoek (aantal keer in opname en replay).

Klok (--shim pad/naar/replay_clock.so): de service krijgt via LD_PRELOAD de wandkloktijd uit de opname.
Zijn de kloklezingen mee opgenomen (de service draaide bij de opname met dezelfde shim en RECORD_CLOCK_FILE=
OPNAME.bin.clock), dan krijgt elk verzoek precies die waarden terug. Anders zet de replay de klok op het moment waarop
de service toen antwoordde, en kan bv. een Date-header een seconde verschillen.

Gebruik:
  python3 replay.py OPNAME.bin --pid PID --cmd "python3 race_app.py {port}" --env REDIS_PORT={stub}
                    [--match inhoud] [--shim ./replay_clock.so]
"""
import argparse
import collections
import os
import shlex
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time

from recfile import read_bin


def since_tai(entries, since):
    """De laatste stukken van een op tijd gesorteerde lijst [(tai, x)], vanaf since, nieuwste eerst."""
    for tai, x in reversed(entries):
        if tai < since:
            return
        yield x


def note_reads(s, clock, busy):
    """Wat de antwoordende thread aan klokken las tussen het verzoek en (het laatste stuk van) dit antwoord.

    shortcut: bediende die thread intussen ook een andere client (event loop, bv. Node), dan zijn de lezingen niet toe
    te wijzen; dan geen lezingen, en zet de replay de klok op het antwoordmoment.
    """
    since, seg = s["segs"][-2][2], len(s["segs"]) - 1
    values = list(since_tai(clock, since))[::-1]
    if any(other is not s for other in since_tai(busy, since)):
        s["reads"].pop(seg, None)
    elif values:
        s["reads"][seg] = values


def labeled(events, pid):
    """Stuurde deze service labels (DTRTAG: node_tag.js, of de Go-race met labels)? Dan wacht de replay per verzoek
    op het label, in plaats van op de klok of de volgorde te gokken."""
    return any(e["pid"] == pid and e["kind"] == "send" and e["data"].startswith(b"DTRTAG ") for e in events)


def note_owners(busy, asked):
    """Voor welk inkomend verzoek deed de service elk verzoek aan een afhankelijkheid? Zet verbinding["owner"][segment]
    op de "start" van die inkomende verbinding.

    Alleen voor threads die hun clients na elkaar bedienen: bij een event loop (overlap) is het niet te zeggen.
    """
    windows = {}
    for thread, traffic in busy.items():
        spans = {}
        for tai, s in traffic:
            spans.setdefault(s["start"], [tai, tai])[1] = tai
        ordered = sorted((a, b, start) for start, (a, b) in spans.items())
        if all(prev[1] <= nxt[0] for prev, nxt in zip(ordered, ordered[1:])):
            windows[thread] = ordered
    for s, seg, thread, tai in asked:
        for a, b, start in windows.get(thread, []):
            if a <= tai <= b:
                s["owner"][seg] = start


def take(queue, owner):
    """Haal uit een rij gelijke verzoeken dat van deze eigenaar (inkomend verzoek), anders het oudste."""
    if owner is not None:
        for i, item in enumerate(queue):
            if item[-1] == owner:
                del queue[i]
                return item
    return queue.popleft()


class Tags:
    """Live labels van node_tag.js tijdens de replay: welke clientpoort hoort bij welke uitgaande poort.

    Per uitgaande poort een wachtrij: elk verzoek verbruikt het eerstvolgende label van zijn poort. Zo hoort een verzoek
    nooit het label van een eerdere verbinding op dezelfde (hergebruikte) poort. Staat expect aan (de opname heeft
    labels van deze service) en stuurde de service bij deze replay een DTRHELLO (ze labelt dus ook nu), dan wordt
    tot 2 s gewacht op een label; anders niet. Zonder die tweede voorwaarde wacht de replay 2 s per verzoek bij een
    service die alleen bij de opname labelt (tag.go met TAG=1).
    """

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 22)  # veel labels tegelijk
        self.sock.bind(("127.0.0.1", 0))
        self.addr = "127.0.0.1:%d" % self.sock.getsockname()[1]
        self.out, self.inbound, self.expect = {}, {}, False  # uitgaande poort -> wachtrij van clientpoorten
        self.hello = False  # DTRHELLO ontvangen: de service labelt ook bij deze replay
        self.lock = threading.Lock()
        threading.Thread(target=self.listen, daemon=True).start()

    def listen(self):
        while True:
            parts = self.sock.recv(4096).split()
            if parts and parts[0] == b"DTRHELLO":
                self.hello = True
            elif len(parts) >= 5 and parts[0] == b"DTRTAG":
                with self.lock:
                    self.out.setdefault(int(parts[2]), collections.deque()).append(int(parts[4]))

    def bind(self, client_port, start):
        """Clientpoort van de replay bij de opgenomen inkomende verbinding met start."""
        with self.lock:
            self.inbound[client_port] = start

    def unbind(self, client_port, start):
        """Verbinding dicht: de poort kan meteen opnieuw gebruikt worden (de service sluit als eerste), dus pas hier los."""
        with self.lock:
            if self.inbound.get(client_port) == start:
                del self.inbound[client_port]

    def owner_next(self, out_port):
        """Voor welk opgenomen inkomend verzoek doet de service dit verzoek op deze uitgaande poort? Verbruikt één label.
        None als onbekend."""
        end = time.monotonic() + (2.0 if self.expect and self.hello else 0)
        while True:
            with self.lock:
                queue = self.out.get(out_port)
                if queue:
                    return self.inbound.get(queue.popleft())
            if time.monotonic() >= end:
                return None
            time.sleep(0.001)


def sessions_of(events, pid, extra=None):
    """Verbindingen van een proces en zijn kindprocessen: lijst van
    {'dir', 'segs': [(kind, bytes, tai)], 'complete', 'start'}.

    Een geërfde socket is aan beide kanten dezelfde verbinding: wat ouder en kind erop doen, komt samen.
    """
    family, open_fds, found = {pid}, {}, []  # open_fds: (proces, fd) -> verbinding
    clock = collections.defaultdict(list)  # (proces, thread) -> kloklezingen [(tai, waarde)]
    pending = {}  # (proces, uitgaande fd) -> inkomende verbinding waarvoor het volgende verzoek is (node_tag.js)
    busy = collections.defaultdict(list)  # (proces, thread) -> verkeer met clients [(tai, verbinding)]
    asked = []  # verzoeken aan een afhankelijkheid: (verbinding, segment, (proces, thread), tai)
    order_refs = []  # gedeelde stappen in opnamevolgorde: ("b", bg-id) of ("c", verbinding) (go_clock/bg, DtrSyncAuto)
    turn_begin, turn_first = {}, {}  # per proces: lopende beurt, en het tijdstip van het eerste uitgaande I/O daarin
    for e in events:
        p, k, fd = e["pid"], e["kind"], e["fd"]
        if k == "fork":
            if p != pid:  # een hergebruikte pid hoort niet meer bij de familie
                family.discard(p)
            for key in [key for key in open_fds if key[0] == p]:
                del open_fds[key]
            if e["len"] in family:
                family.add(p)
                open_fds.update({(p, f): s for (owner, f), s in list(open_fds.items()) if owner == e["len"]})
            continue
        if p not in family:
            continue
        if k == "send" and p in turn_begin and (p, fd) in open_fds and open_fds[p, fd]["dir"] == "out" \
                and not e["data"].startswith(b"DTR") and p not in turn_first:
            turn_first[p] = e["tai"]  # eerste uitgaande I/O binnen de beurt: de beurt staat in de volgorde op dit moment
        if k == "send" and e["data"].startswith(b"DTRSYNCB "):  # begin van een beurt (dtr_order.go, alleen opname)
            turn_begin[p] = e["data"].split()[1]
            turn_first.pop(p, None)
            continue
        if k == "send" and e["data"].startswith(b"DTRTLS "):  # node_tag.js: deze verbinding is TLS, inhoud komt als DTRPLAIN
            fd_tls = int(e["data"].split()[1])
            if (p, fd_tls) in open_fds:
                open_fds[p, fd_tls]["segs"].clear()  # de versleutelde handshake van voor de markering weggooien
                open_fds[p, fd_tls]["tls"] = open_fds[p, fd_tls]["plain"] = True
            continue
        if k == "send" and e["data"].startswith(b"DTRPLAIN "):  # ontsleutelde inhoud van node_tag.js (exacte kerneltijd)
            head, _, body = e["data"].partition(b"\n")
            _, dirc, fd_p, _ = head.split()
            key = p, int(fd_p)
            if key in open_fds:
                conn = open_fds[key]
                if not conn.get("plain"):  # eerste ontsleutelde stuk: de versleutelde handshake van ervoor weggooien
                    conn["segs"].clear()
                    conn["tls"] = conn["plain"] = True
                kind = "recv" if dirc == b"R" else "send"
                if conn["segs"] and conn["segs"][-1][0] == kind:
                    conn["segs"][-1] = (kind, conn["segs"][-1][1] + body, conn["segs"][-1][2])
                else:
                    conn["segs"].append((kind, body, e["tai"]))
            continue
        if k == "send" and e["data"].startswith(b"DTRCLK bg"):  # klok van een achtergrond-goroutine (geen verbinding)
            parts = e["data"].split()
            if extra is not None and len(parts) >= 5:
                extra.setdefault("bg", collections.defaultdict(list))[int(parts[1][2:])].extend(int(x) for x in parts[2:5])
            continue
        if k == "send" and e["data"].startswith(b"DTRSYNC "):  # beurt van een gedeelde stap: b<bg-id> of c<fd>
            parts = e["data"].split()
            # sleutel van de beurt: het eerste uitgaande I/O binnen de beurt (dat bepaalt de volgorde van de afhankelijkheid),
            # anders het einde van de beurt
            key_tai = turn_first.pop(p, e["tai"])
            turn_begin.pop(p, None)
            if extra is not None and len(parts) >= 2:
                if parts[1][:1] == b"b":
                    order_refs.append(("b", int(parts[1][1:]), key_tai))
                elif parts[1][:1] == b"c" and (p, int(parts[1][1:])) in open_fds:
                    order_refs.append(("c", open_fds[p, int(parts[1][1:])], key_tai))
            continue
        if k == "send" and e["data"].startswith(b"DTRCLK "):  # klok van de Go-overlay: sec nsec mono per aanroep
            parts = e["data"].split()
            if len(parts) >= 5 and (p, int(parts[1])) in open_fds:
                open_fds[p, int(parts[1])].setdefault("clock", []).extend(int(x) for x in parts[2:5])
            continue
        if k == "send" and e["data"].startswith(b"DTRHELLO"):  # warm-up van node_tag.js (UDP): geen verkeer
            continue
        if k == "send" and e["data"].startswith(b"DTRTAG "):  # label van node_tag.js: niet als verkeer tellen
            parts = e["data"].split()
            if len(parts) >= 5 and (p, int(parts[3])) in open_fds:
                inbound, out = open_fds[p, int(parts[3])], open_fds.get((p, int(parts[1])))
                # een nieuwe verbinding: de data kan vóór het label verstuurd zijn (label bij 'connect')
                # geen tijdvenster: het label kan na de schrijfactie binnenkomen (gemeten: 5,4 ms); het laatste ongekoppelde
                # verzendstuk op dezelfde verbinding is dan toch dat verzoek
                if out and out["segs"] and out["segs"][-1][0] == "send" and len(out["segs"]) - 1 not in out["owner"]:
                    out["owner"][len(out["segs"]) - 1] = inbound["start"]
                else:
                    pending[p, int(parts[1])] = inbound
            continue
        if k in ("accept", "socket"):
            open_fds[p, fd] = {"dir": "in" if k == "accept" else "out", "segs": [], "complete": True,
                               "start": e["tai"], "tls": False, "reads": {}, "owner": {}}
            found.append(open_fds[p, fd])
        elif k == "time":
            clock[p, e["tid"]].append((e["tai"], e["len"]))
        elif k in ("send", "recv") and (p, fd) in open_fds and not open_fds[p, fd].get("plain"):
            s = open_fds[p, fd]
            if len(e["data"]) < e["len"]:
                s["complete"] = False  # inhoud afgekapt: deze verbinding kan niet exact worden nagespeeld
            if s["segs"] and s["segs"][-1][0] == k:
                kind, data, tai = s["segs"][-1]
                s["segs"][-1] = (kind, data + e["data"], tai)
            else:
                s["segs"].append((k, e["data"], e["tai"]))
                if k == "send" and s["dir"] == "out":
                    asked.append((s, len(s["segs"]) - 1, (p, e.get("tid")), e["tai"]))
            if k == "send" and s["dir"] == "out" and (p, fd) in pending:
                s["owner"][len(s["segs"]) - 1] = pending.pop((p, fd))["start"]
            if s["dir"] == "in":
                thread = p, e.get("tid")
                if k == "send" and len(s["segs"]) > 1:
                    note_reads(s, clock.get(thread, []), busy[thread])
                busy[thread].append((e["tai"], s))
        elif k == "tls" and (p, fd) in open_fds:
            # vanaf hier ontsleutelde inhoud; de aanloop in klare tekst (PostgreSQL, STARTTLS) hoort bij het
            # opzetten van TLS en valt weg
            open_fds[p, fd]["segs"].clear()
            open_fds[p, fd]["tls"] = True
        elif k == "close":
            open_fds.pop((p, fd), None)
    note_owners(busy, asked)
    res = sorted((s for s in found if s["segs"] and not is_netlink(s)), key=lambda s: s["start"])
    for i, s in enumerate(res):
        s["idx"] = i  # de volgnummer van de verbinding in de replay (ook voor de klok-overlay: <port>.idx)
    if extra is not None:
        # beurt-id's: bg-id als zodanig, verbinding als 1000 + volgnummer. Verbindingen die niet in res staan, vallen weg.
        kept = [r for r in order_refs if r[0] == "b" or "idx" in r[1]]
        extra["order"] = [r[1] if r[0] == "b" else 1000 + r[1]["idx"] for r in kept]
        extra["order_t"] = [r[2] for r in kept]  # opnametijd per beurt: voor de volgorde over services heen
    return res


def is_netlink(sess):
    """Een uitgaande netlink-verbinding (bv. de JVM die netwerkinterfaces opvraagt) is geen afhankelijkheid: het
    eerste verstuurde bericht begint met een netlink-kop waarvan de lengte-invoer gelijk is aan de bericht-lengte."""
    if sess["dir"] != "out" or not sess["segs"] or sess["segs"][0][0] != "send":
        return False
    data = sess["segs"][0][1]
    return len(data) >= 16 and struct.unpack_from("<I", data)[0] == len(data)


TLS_HELLO = b"\x16\x03"
TLS_HINT = ("verbinding met TLS die niet ontsleuteld is opgenomen (dat lukt alleen met libssl die zelf op de socket "
            "werkt: niet bij Node, Go of Java). Zet TLS tussen deze partijen uit tijdens opname en replay")
TLS_OUT_NOTE = ("uitgaande TLS is ontsleuteld opgenomen en wordt in klare tekst nagespeeld; de service moet bij de "
                "replay klare tekst naar de afhankelijkheid sturen (bv. DEP_PLAIN=1 in race_redis_tls.js)")


def connect_service(port, sess, timeout):
    """Verbinding van de nagespeelde client met de service; met TLS als de opgenomen verbinding TLS had."""
    conn = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    if sess.get("tls"):
        ctx = ssl.create_default_context()
        ctx.check_hostname = False  # onze eigen service op localhost, met haar (test)certificaat
        ctx.verify_mode = ssl.CERT_NONE
        conn = ctx.wrap_socket(conn)
    return conn


def uses_tls(sessions):
    """Begint een verbinding met een TLS-handshake? Ook na een korte aanloop in klare tekst (PostgreSQL, SMTP)."""
    return any(data.startswith(TLS_HELLO) for s in sessions for _, data, _ in s["segs"][:4])


def request_pairs(sessions):
    """Voor --match inhoud: verzoek (bytes) -> [(antwoord, eigenaar)] in opnamevolgorde, over alle uitgaande
    verbindingen."""
    pairs = []
    for s in sessions:
        segs = s["segs"]
        for i, (kind, data, tai) in enumerate(segs):
            if kind == "send":
                reply = segs[i + 1][1] if i + 1 < len(segs) and segs[i + 1][0] == "recv" else b""
                pairs.append((tai, data, reply, s.get("owner", {}).get(i)))
    table = collections.defaultdict(collections.deque)
    for _, req, reply, owner in sorted(pairs, key=lambda p: p[0]):
        table[req].append((reply, owner))
    return table


def served_order(inbound):
    """Inkomende verbindingen in de volgorde waarin de service ze beantwoordde (niet per se die van accept)."""
    return sorted(inbound, key=lambda s: next((t for k, _, t in s["segs"] if k == "send"), s["start"]))


def free_port():
    """Een vrije poort: een vaste poort kan na een vorige run nog bezet zijn (TIME_WAIT)."""
    with socket.socket() as s:
        s.bind(("0.0.0.0", 0))
        return s.getsockname()[1]


def start_service(cmd, env):
    err = tempfile.TemporaryFile()
    proc = subprocess.Popen(shlex.split(cmd), env=env, stdout=subprocess.DEVNULL, stderr=err)
    proc.err = err
    return proc


def turn_order(inbound, order):
    """Inkomende verbindingen in de volgorde van hun eerste beurt (DtrSyncAuto, beurt-id 1000 + volgnummer) in de
    opname. None als niet elke verbinding een beurt heeft; dan blijft de volgorde van beantwoorden (served_order).
    Nodig omdat een antwoord na de beurt nog kan inhalen (de response wordt pas na de handler geflusht): in die
    volgorde zou een verzoek wachten op een beurt van een verzoek dat nog niet verstuurd is."""
    first = {}
    for pos, bid in enumerate(order):
        if bid >= 1000:
            first.setdefault(bid - 1000, pos)
    if not inbound or any(s.get("idx") not in first for s in inbound):
        return None
    return sorted(inbound, key=lambda s: first[s["idx"]])


def wait_started(procs, ports, timeout=10.0):
    """Wacht tot elke service op zijn poort luistert, of tot hij gestopt is. Geeft de sterfnotities van de
    services, per service in dezelfde volgorde als procs (None = klaar)."""
    end = time.monotonic() + timeout
    waiting = list(zip(procs, ports))
    while waiting and time.monotonic() < end:
        still = []
        for proc, port in waiting:
            if proc.poll() is not None:
                continue
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            except OSError:
                still.append((proc, port))
        waiting = still
        if waiting:
            time.sleep(0.05)
    out = []  # per service: sterfnotitie, of een melding dat hij niet luistert; None als hij klaar is
    for proc, port in zip(procs, ports):
        if death_note(proc):
            out.append(death_note(proc))
        elif any(p is proc for p, _ in waiting):
            out.append(f"service luistert niet op poort {port} binnen {timeout:.0f} s")
        else:
            out.append(None)
    return out


def death_note(proc):
    """Foutuitvoer als de service al gestopt is, anders None."""
    if proc.poll() is None:
        return None
    proc.err.seek(0)
    tail = proc.err.read().decode(errors="replace").strip().splitlines()[:3]
    return f"service gestopt met code {proc.returncode}: " + " | ".join(tail)


def read_exact(conn, n, timeout=10.0):
    conn.settimeout(timeout)
    buf = b""
    while len(buf) < n:
        try:
            chunk = conn.recv(n - len(buf))
        except socket.timeout:
            break
        if not chunk:
            break
        buf += chunk
    return buf


def first_diff(a, b):
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            return i
    return min(len(a), len(b)) if len(a) != len(b) else -1


class Report:
    def __init__(self, free=()):
        self.free = [f.encode() for f in free]
        self.lock = threading.Lock()
        self.diffs = {"in": [], "out": []}
        self.checked = {"in": 0, "out": 0}

    def is_free(self, req):
        """Verbindings-handshake (--free): mag minder of meer keer voorkomen dan in de opname."""
        return any(f in req for f in self.free)

    def compare(self, direction, where, expected, got):
        with self.lock:
            self.checked[direction] += 1
            i = first_diff(expected, got)
            if i >= 0:
                self.diffs[direction].append((where, i, expected[max(0, i - 20):i + 40], got[max(0, i - 20):i + 40]))

    def note(self, direction, where, expected, got):
        with self.lock:
            self.diffs[direction].append((where, 0, expected, got))


def clock_block(generation, values):
    """Blok voor één clientpoort: teller, aantal, hoogstens PER_PORT - 2 waarden (bij meer: de eersten en de laatste)."""
    room = PER_PORT - 2
    if len(values) > room:
        values = values[:room - 1] + values[-1:]
    return struct.pack(f"<{2 + len(values)}q", generation, len(values), *values)


PER_PORT = 34
OWNERS = 8 * (1 + 65536 * PER_PORT)  # daarna per lokale poort naar een afhankelijkheid: voor welke clientpoort


class Clock:
    """Gedeelde wandklok voor de shim, in een bestand dat de service via mmap leest (indeling: zie replay_clock.c)."""

    def __init__(self, offset_ns):
        self.offset = offset_ns
        fd, self.path = tempfile.mkstemp(prefix="replay_clock_")
        os.ftruncate(fd, OWNERS + 8 * 65536)
        self.clients = {}  # clientpoort -> "start" van de opgenomen inkomende verbinding
        self.fd = fd
        self.generation = 0
        self.lock = threading.Lock()

    def owner_of(self, local_port):
        """Voor welk opgenomen inkomend verzoek stuurt de service op deze lokale poort? None als dat niet bekend is."""
        port = struct.unpack("<q", os.pread(self.fd, 8, OWNERS + 8 * local_port))[0]
        return self.clients.get(port)

    def set_tai(self, tai, port=None, reads=None):
        """Zet de klok op tai; voor clientpoort port op de opgenomen kloklezingen, als die er zijn."""
        value = tai + self.offset
        os.pwrite(self.fd, struct.pack("<q", value), 0)
        if port is not None:
            with self.lock:
                self.generation += 1
                generation = self.generation
            os.pwrite(self.fd, clock_block(generation, reads or [value]), 8 * (1 + port * PER_PORT))


def play_outbound_order(conn, sess_no, sess, report):
    """Stub-kant van een uitgaande verbinding, gekoppeld op volgorde."""
    conn = server_side_tls(conn)  # de service kan TLS praten (SSLEngine-client): dan spreekt de stub TLS terug
    for seg_no, (kind, data, _) in enumerate(sess["segs"]):
        if kind == "send":  # de service stuurde dit naar zijn afhankelijkheid
            report.compare("out", f"verbinding {sess_no}, segment {seg_no}", data, read_exact(conn, len(data)))
        else:               # de afhankelijkheid antwoordde dit
            conn.sendall(data)
    conn.close()


def owner_for(port, clock, tags):
    """Eigenaar van een verzoek op deze uitgaande poort. Labels van node_tag.js eerst (exact per verzoek), dan de
    klok-shim (die weet bij een event loop niet wie het was), dan labels zonder node-preload."""
    if tags and tags.expect:
        owner = tags.owner_next(port)
        if owner is not None:
            return owner
    owner = clock.owner_of(port) if clock else None
    if owner is None and tags:
        owner = tags.owner_next(port)
    return owner


def server_side_tls(conn):
    """Begint de service met een TLS-handshake (0x16), dan spreekt de replay TLS terug met TLS_CERT/TLS_KEY."""
    conn.settimeout(10)
    if conn.recv(1, socket.MSG_PEEK) != b"":
        return conn
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(os.environ["TLS_CERT"], os.environ["TLS_KEY"])
    return ctx.wrap_socket(conn, server_side=True)


def client_side_tls(sock):
    """Naar een afhankelijkheid met TLS (DTR_DEP_TLS=1): het testcertificaat is de CA; de verificatie blijft aan."""
    ctx = ssl.create_default_context(cafile=os.environ["TLS_CERT"])
    return ctx.wrap_socket(sock, server_hostname="localhost")


def play_outbound_content(conn, table, used, report, clock=None, tags=None):
    """Stub-kant van een uitgaande verbinding, gekoppeld op inhoud: elk verzoek krijgt zijn opgenomen antwoord."""
    conn = server_side_tls(conn)
    buf = b""
    while True:
        try:
            chunk = conn.recv(65536)
        except socket.timeout:
            break
        if not chunk:
            break
        buf += chunk
        while buf:
            port = conn.getpeername()[1]
            # de eigenaar kan even wachten op een label: dat buiten het slot doen, anders blokkeert het alle andere stubs
            owner = owner_for(port, clock, tags) if table.get(buf) and not report.is_free(buf) else None
            with report.lock:
                hit = table.get(buf)
                if hit and report.is_free(buf):
                    reply = hit[0][0]  # niet opgebruiken en niet tellen
                else:
                    reply = take(hit, owner)[0] if hit else None
                    if reply is not None:
                        used[buf] += 1
            if reply is not None:
                conn.sendall(reply)
                buf = b""
            elif any(k.startswith(buf) for k in table):
                break  # verzoek nog niet compleet: wacht op meer bytes
            else:
                report.note("out", "onbekend verzoek (niet in de opname)", b"", buf[:60])
                conn.close()
                return
    conn.close()


class DateSlots:
    """Per clientpoort de Date-seconde van het opgenomen antwoord. Een service met een Date-cache (Node) leest die uit
    een bestand dat de replay bijhoudt, zodat de header exact de opgenomen is (zie node_tag.js)."""

    def __init__(self):
        fd, self.path = tempfile.mkstemp(prefix="replay_date_")
        os.ftruncate(fd, 8 * 65536)
        self.fd = fd

    def set(self, port, sec):
        os.pwrite(self.fd, struct.pack("<q", sec), 8 * port)


class ClockSlots:
    """Per replay-clientpoort de klokwaarden (sec, nsec, mono) van de opgenomen verbinding. Een Go-service met de
    klok-overlay (go_clock/) leest per verbinding alleen de eigen waarden, zodat de volgorde over goroutines heen er
    niet toe doet."""

    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="replay_clock_")
        self.order_path = os.path.join(self.dir, "order")

    def set(self, port, vals, idx=None):
        with open(os.path.join(self.dir, str(port)), "wb") as f:
            f.write(struct.pack("<%dq" % len(vals), *vals))
        if idx is not None:  # volgnummer van de verbinding, voor de beurt-id van DtrSyncAuto (go_clock/bg)
            with open(os.path.join(self.dir, f"{port}.idx"), "w") as f:
                f.write(str(idx))

    def bg(self, bg_id, vals):
        """Klokstroom van een achtergrond-goroutine (bg<id>), in de opnamevolgorde van die goroutine."""
        with open(os.path.join(self.dir, f"bg{bg_id}"), "wb") as f:
            f.write(struct.pack("<%dq" % len(vals), *vals))

    def order(self, ids):
        """Opnamevolgorde van de gedeelde stappen (beurt-id's), zie go_clock/bg/timepkg/dtr_order.go."""
        with open(self.order_path, "wb") as f:
            f.write(struct.pack("<%dq" % len(ids), *ids))


def recorded_date(sess):
    """De Date-seconde uit het opgenomen antwoord van deze verbinding (0 als er geen is)."""
    import email.utils
    import re
    for kind, data, _ in sess["segs"]:
        m = kind == "send" and re.search(rb"\r\nDate: ([^\r]+)", data, re.I)
        if m:
            return int(email.utils.parsedate_to_datetime(m.group(1).decode()).timestamp())
    return 0


def play_inbound(port, sess_no, sess, report, clock, tags=None, dates=None, clock_slots=None):
    """Client-kant van een inkomende verbinding van de service."""
    conn = connect_service(port, sess, 10)
    if tags:
        tags.bind(conn.getsockname()[1], sess["start"])
    if dates:
        dates.set(conn.getsockname()[1], recorded_date(sess))
    if clock_slots is not None:
        clock_slots.set(conn.getsockname()[1], sess.get("clock", []), sess.get("idx"))
    segs = sess["segs"]
    for seg_no, (kind, data, tai) in enumerate(segs):
        if kind == "recv":  # de service ontving dit van de client
            if clock:
                # klok op het moment waarop de service toen antwoordde (anders: het moment van ontvangst)
                nxt = segs[seg_no + 1][2] if seg_no + 1 < len(segs) else tai
                clock.clients[conn.getsockname()[1]] = sess["start"]
                clock.set_tai(nxt, conn.getsockname()[1], sess.get("reads", {}).get(seg_no + 1))
            conn.sendall(data)
        else:               # de service stuurde dit terug
            report.compare("in", f"verbinding {sess_no}, segment {seg_no}", data, read_exact(conn, len(data)))
    if tags:
        tags.unbind(conn.getsockname()[1], sess["start"])
    conn.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("opname")
    ap.add_argument("--pid", type=int, required=True)
    ap.add_argument("--cmd", required=True, help="commando van de service; {port} en {stub} worden ingevuld")
    ap.add_argument("--env", action="append", default=[], help="NAAM=waarde, {stub} wordt ingevuld")
    ap.add_argument("--port", type=int, default=0, help="poort waarop de service in de replay luistert (0 = vrije poort)")
    ap.add_argument("--match", choices=["volgorde", "inhoud"], default="volgorde")
    ap.add_argument("--shim", help="pad naar replay_clock.so om de wandklok uit de opname te gebruiken")
    ap.add_argument("--free", action="append", default=[],
                    help="bij --match inhoud: verzoeken met deze tekst (handshake van een pool) tellen niet mee")
    args = ap.parse_args()

    events = read_bin(args.opname)
    extra = {}
    sess = sessions_of(events, args.pid, extra)
    inbound = [s for s in sess if s["dir"] == "in"]
    outbound = [s for s in sess if s["dir"] == "out"]
    if not sess:
        print(f"geen verbindingen van pid {args.pid} (of zijn kindprocessen) in de opname")
        return 1
    if uses_tls(sess):
        print(f"pid {args.pid}: {TLS_HINT}")
        return 1
    if any(s["tls"] for s in outbound):
        print(TLS_OUT_NOTE)
    incomplete = sum(1 for s in sess if not s["complete"])
    print(f"opname: {len(inbound)} inkomende en {len(outbound)} uitgaande verbindingen van pid {args.pid}"
          + (f", {incomplete} met afgekapte inhoud" if incomplete else ""))

    clock = None
    tags = Tags()
    tags.expect = labeled(events, args.pid)
    dates = DateSlots()
    clock_slots = ClockSlots()
    for bg_id, vals in extra.get("bg", {}).items():
        clock_slots.bg(bg_id, vals)
    clock_slots.order(extra.get("order", []))
    env = dict(os.environ, DTR_TAG_ADDR=tags.addr, DTR_DATE_FILE=dates.path, DTR_NOPLAIN="1", DTR_CLOCK_SLOT_DIR=clock_slots.dir,
               DTR_BG_DIR=clock_slots.dir, DTR_ORDER_FILE=clock_slots.order_path)
    if args.shim:
        offsets = [e["len"] for e in events if e["kind"] == "clock"]
        if offsets:
            clock = Clock(offsets[0])
            clock.set_tai(sess[0]["start"] if sess else 0)
            env["LD_PRELOAD"] = os.path.abspath(args.shim)
            env["REPLAY_CLOCK_FILE"] = clock.path
        else:
            print("geen klokrecord in de opname: klok niet gevirtualiseerd")

    report = Report(args.free)
    table = request_pairs(outbound) if args.match == "inhoud" else None
    recorded_counts = {k: len(v) for k, v in table.items()} if table is not None else {}
    used = collections.Counter()

    stub = socket.socket()
    stub.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    stub.bind(("127.0.0.1", 0))
    stub.listen(4096)  # veel verzoeken tegelijk: een kleine wachtrij laat verbindingen seconden wachten
    stub_port = stub.getsockname()[1]

    def accept_loop():
        i = 0
        while True:
            conn, _ = stub.accept()
            if table is not None:
                target, a = play_outbound_content, (conn, table, used, report, clock, tags)
            elif i < len(outbound):
                target, a = play_outbound_order, (conn, i, outbound[i], report)
            else:
                report.note("out", "extra verbinding (niet in de opname)", b"", b"")
                conn.close()
                continue
            threading.Thread(target=target, args=a, daemon=True).start()
            i += 1

    threading.Thread(target=accept_loop, daemon=True).start()

    args.port = args.port or free_port()
    fill = {"port": str(args.port), "stub": str(stub_port)}
    for kv in args.env:
        name, value = kv.split("=", 1)
        env[name] = value.format(**fill)
    proc = start_service(args.cmd.format(**fill), env)
    try:
        notes = [n for n in wait_started([proc], [args.port]) if n]
        if notes:
            print(*notes, sep="\n")
            return 1
        if table is None:
            # één voor één, in beurtvolgorde als de service gedeelde stappen heeft, anders in de volgorde van beantwoorden
            for i, s in enumerate(turn_order(inbound, extra.get("order", [])) or served_order(inbound)):
                play_inbound(args.port, i, s, report, clock, tags, dates, clock_slots)
        else:
            # inhoud: inkomende verbindingen gelijktijdig, met dezelfde onderlinge starttijden als in de opname,
            # zodat de service evenveel gelijktijdigheid ziet (en bv. evenveel pool-verbindingen opent)
            t0 = inbound[0]["start"] if inbound else 0
            start = time.monotonic()

            def delayed(i, s):
                time.sleep(max(0.0, (s["start"] - t0) / 1e9 - (time.monotonic() - start)))
                play_inbound(args.port, i, s, report, clock, tags, dates, clock_slots)

            threads = [threading.Thread(target=delayed, args=(i, s)) for i, s in enumerate(inbound)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        time.sleep(0.5)
    finally:
        proc.terminate()

    if table is not None:
        for req, n in recorded_counts.items():
            if used[req] != n and not report.is_free(req):
                report.note("out", f"verzoek {req[:40]!r}: opname {n} keer, replay {used[req]} keer", b"", b"")

    # "identiek" mag alleen als alles ook echt vergeleken is
    for direction, group, done in (("in", inbound, report.checked["in"]),
                                   ("out", outbound, report.checked["out"] if table is None else sum(used.values()))):
        want = sum(1 for s in group for seg in s["segs"]
                   if seg[0] == "send" and not (direction == "out" and table is not None and report.is_free(seg[1])))
        if (group or direction == "in") and (want == 0 or done < want):  # zonder inkomend valt er niets na te spelen
            report.note(direction, f"niet alles vergeleken: {done} van {want} opgenomen berichten "
                                   f"in {len(group)} verbindingen", b"", b"")

    for direction, label in (("out", "uitgaand (service -> afhankelijkheden)"), ("in", "inkomend (service -> clients)")):
        d = report.diffs[direction]
        checked = report.checked[direction] if direction == "in" or table is None else sum(used.values())
        print(f"{label}: {checked} vergeleken, {len(d)} verschillend")
        for where, i, exp, got in d[:3]:
            print(f"  {where}" + (f", byte {i}:" if exp or got else ""))
            if exp or got:
                print(f"    opname: {exp!r}")
                print(f"    replay: {got!r}")
    same_out = not report.diffs["out"]
    same_in = not report.diffs["in"]
    print(("UITGAAND IDENTIEK" if same_out else "UITGAAND WIJKT AF") + ", "
          + ("INKOMEND IDENTIEK" if same_in else "INKOMEND WIJKT AF"))
    return 0 if same_out else 1


if __name__ == "__main__":
    sys.exit(main())
