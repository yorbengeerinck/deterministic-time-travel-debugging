"""Cluster-replay: meerdere services tegelijk opnieuw afspelen tegen hun echte, gedeelde afhankelijkheid.

Tussen elke service en de afhankelijkheid (bv. Redis) staat een proxy die:
- controleert dat de service het verzoek stuurt dat hij in de opname stuurde (bytes, protocol-onafhankelijk);
- de verzoeken van alle services alleen doorlaat in de volgorde van de opname, zodat de afhankelijkheid ze in
  dezelfde volgorde uitvoert (de interleaving tussen services wordt dus nagespeeld);
- de antwoorden van de echte afhankelijkheid vergelijkt met de opname (afwijkende staat wordt zichtbaar).
De inkomende verzoeken van clients komen uit de opname.

Klok (--shim pad/naar/replay_clock.so): elke service krijgt zijn eigen klokbestand met de wandkloktijd uit de
opname; dan worden de antwoorden aan clients byte voor byte vergeleken (ook de Date-header), anders alleen de body.

Een service mag meerdere verbindingen naar de afhankelijkheid openen: verzoeken worden op inhoud herkend.
Met --free TEKST (bv. SETINFO) vallen verbindings-handshakes buiten de volgorde: een pool opent niet bij elke
run evenveel verbindingen. Met --concurrent (services met threads) worden inkomende verzoeken overlappend afgevuurd. De shim geeft elke
thread of kindproces de klok van het verzoek dat het las; alleen bij een event loop of Go kunnen headers verschillen.

Willekeurige bytes in een antwoord van de afhankelijkheid maskeer je met --mask, bv. de sessiesleutel van
PostgreSQL: --mask 'K\\x00\\x00\\x00\\x0c.{8}'

Beperkingen: de beginstand van de afhankelijkheid staat niet in de opname (geef die met --init op) en alle
uitgaande verbindingen van een service gaan naar dezelfde afhankelijkheid.

Meerdere hosts: geef per host een opname mee. De volgorde tussen hosts komt uit de TAI-tijden, dus ze is maar zo
nauwkeurig als de kloksynchronisatie (NTP: orde milliseconden). Is de afhankelijkheid zelf opgenomen, geef dan
--dep-pid: de volgorde komt dan uit haar ontvangsttijden (één klok).

Gebruik:
  python3 replay_cluster.py race2.bin --service "PID=python3 race_app.py {port}" --service "PID2=..." \\
      --dep 127.0.0.1:6379 --dep-env REDIS_PORT --init "redis-cli set stock 10" --check "redis-cli get stock"
"""
import argparse
import bisect
import collections
import itertools
import os
import re
import shlex
import socket
import subprocess
import sys
import threading
import time

from recfile import read_bin
from replay import turn_order, wait_started, labeled, TLS_HELLO, TLS_HINT, TLS_OUT_NOTE, Clock, ClockSlots, DateSlots, Tags, client_side_tls, connect_service, owner_for, recorded_date, server_side_tls, death_note, first_diff, free_port, read_exact, served_order, sessions_of, start_service, take, uses_tls


class Sequencer:
    """Houdt bij welk verzoek (service, volgnummer) in de opname als volgende aan de beurt is."""

    def __init__(self, order):
        self.order = order  # lijst (pid, k) in opnamevolgorde
        self.index = {item: i for i, item in enumerate(order)}
        self.pos = 0
        self.done = collections.Counter()  # per service: aantal doorgelaten verzoeken
        self.cond = threading.Condition()
        self.stalled = False
        self.skipped = 0  # verzoeken uit de opname die nooit op hun beurt kwamen
        self.late = 0  # verzoeken die pas kwamen nadat hun beurt was overgeslagen

    def _wait(self, ready, timeout):
        """Wacht tot ready(). Na timeout seconden zonder enige vooruitgang is de replay vastgelopen: dan faalt
        elke volgende wacht meteen, in plaats van elk verzoek opnieuw de volle timeout te laten uitzitten."""
        with self.cond:
            while not ready() and not self.stalled:
                pos = self.pos
                if not self.cond.wait_for(lambda: ready() or self.stalled or self.pos != pos, timeout=timeout):
                    self.stalled = True
                    if self.pos < len(self.order):
                        print(f"vastgelopen op positie {self.pos}: wacht op (service, verzoek) {self.order[self.pos]}",
                              file=sys.stderr, flush=True)
                    self.cond.notify_all()
            return ready()

    def wait_turn(self, pid, k, timeout=20):
        """Wacht tot dit verzoek aan de beurt is. Komt er binnen timeout seconden geen vooruitgang, dan wacht de
        volgorde op een verzoek dat niet (meer) komt: de ontbrekende verzoeken worden overgeslagen (en gemeld), zodat
        de replay doorloopt in plaats van vast te lopen. Een verzoek dat na het overslaan komt, gaat direct door."""
        idx = self.index.get((pid, k))
        with self.cond:
            while idx is not None and idx > self.pos:
                pos = self.pos
                if not self.cond.wait_for(lambda: self.pos != pos, timeout=timeout):
                    self.skipped += idx - self.pos
                    print(f"overgeslagen: opnamepositie {self.pos} t/m {idx - 1} kwam niet binnen", file=sys.stderr, flush=True)
                    self.pos = idx
                    self.cond.notify_all()
            if idx is not None and idx < self.pos:
                self.late += 1
            return True

    def advance(self, pid, k):
        with self.cond:
            if self.index.get((pid, k)) == self.pos:
                self.pos += 1
            self.done[pid] += 1
            self.cond.notify_all()

    def wait_done(self, pid, n, timeout=15):
        return self._wait(lambda: self.done[pid] >= n, timeout)


class SyncCoord:
    """Volgorde van gedeelde stappen over services heen (go_clock/bg, DtrSyncAuto).

    Elke service vraagt een beurt (WANT svc id) en krijgt die pas als GO, in de opnamevolgorde over alle services. De
    beurt is klaar als de service DONE stuurt; dan gaat de volgende. Staat de volgende beurt stil (de service vraagt hem
    niet, bv. een beurt die bij de opname wel maar bij de replay niet komt), dan wordt die na SKIP_AFTER seconden
    overgeslagen en gemeld, net als Sequencer voor verzoeken naar de afhankelijkheid.
    """
    SKIP_AFTER = 2.0

    def __init__(self, entries):
        self.entries = entries  # [(svc, id)] in opnamevolgorde
        self.pos, self.busy, self.skipped = 0, False, 0
        self.pending = collections.defaultdict(collections.deque)  # (svc, id) -> [adres]
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.addr = "127.0.0.1:%d" % self.sock.getsockname()[1]
        self.lock = threading.Lock()
        self.moved = time.monotonic()
        threading.Thread(target=self.listen, daemon=True).start()
        threading.Thread(target=self.watch, daemon=True).start()

    def listen(self):
        while True:
            data, addr = self.sock.recvfrom(4096)
            parts = data.split()
            if len(parts) != 3:
                continue
            with self.lock:
                if parts[0] == b"WANT":
                    self.pending[int(parts[1]), int(parts[2])].append(addr)
                elif parts[0] == b"DONE" and self.busy:
                    self.busy = False
                    self.pos += 1
                    self.moved = time.monotonic()
                self.grant()

    def grant(self):  # aanroeper houdt het slot
        if self.busy or self.pos >= len(self.entries):
            return
        key = self.entries[self.pos]
        if self.pending[key]:
            addr = self.pending[key].popleft()
            self.busy = True
            self.sock.sendto(b"GO %d %d" % key, addr)

    def watch(self):
        while True:
            time.sleep(0.05)
            with self.lock:
                if self.busy or self.pos >= len(self.entries):
                    continue
                if time.monotonic() - self.moved >= self.SKIP_AFTER and not self.pending[self.entries[self.pos]]:
                    print(f"beurt {self.entries[self.pos]} kwam niet binnen (overgeslagen)", file=sys.stderr, flush=True)
                    self.pos += 1
                    self.skipped += 1
                    self.moved = time.monotonic()
                    self.grant()


def release_points(own_times):
    """own_times: eigen verzendtijden van de verzoeken van een service, in de volgorde waarin ze doorgelaten
    worden. Het resultaat is stijgend: bisect(resultaat, t) = aantal verzoeken vooraan die allemaal voor t
    verstuurd waren. Meer eisen voor een inkomend verzoek zou kunnen vastlopen, als de afhankelijkheid verzoeken
    van verschillende verbindingen in een andere volgorde las dan ze verstuurd werden."""
    return list(itertools.accumulate(own_times, max))


class Claims:
    """De opgenomen verzoeken van één service, op te eisen op inhoud via om het even welke verbinding.

    reqs: (verzoek, antwoord) of (verzoek, antwoord, eigenaar). Gelijke verzoeken (zelfde bytes) gaan naar hun
    eigenaar (het inkomende verzoek waarvoor ze gedaan werden), en anders in opnamevolgorde.
    """

    def __init__(self, reqs, free=()):
        self.table = collections.defaultdict(collections.deque)
        self.free = dict(free)  # verzoek -> antwoord: buiten de volgorde, zo vaak als de service wil
        for k, (req, reply, *owner) in enumerate(reqs):
            self.table[req].append((k, reply, owner[0] if owner else None))
        self.lock = threading.Lock()

    def claim(self, buf, owner_of=None):
        """(k, antwoord) als buf precies een nog niet opgeëist verzoek is (k is None bij een vrij verzoek);
        True als er meer bytes nodig zijn. owner_of wordt pas aangeroepen als er echt een verzoek wordt opgeëist."""
        # de eigenaar kan even wachten op een label: dat buiten het slot, anders blokkeert het alle andere verbindingen
        owner = owner_of() if owner_of and self.table.get(buf) and buf not in self.free else None
        with self.lock:
            if buf in self.free:
                return None, self.free[buf]
            if self.table.get(buf):
                return take(self.table[buf], owner)[:2]
            open_reqs = [req for req, q in self.table.items() if q] + list(self.free)
            return True if any(req.startswith(buf) for req in open_reqs) else None


def masked(data, masks):
    """Bytes die elke run anders zijn (bv. een willekeurige sessiesleutel) wegmaskeren voor de vergelijking."""
    for m in masks:
        data = m.sub(b"<mask>", data)
    return data


def pick_recording(recordings, pid):
    """De opname (host) waarin deze pid zit."""
    hits = [ev for ev in recordings if any(e["pid"] == pid for e in ev)]
    if len(hits) != 1:  # shortcut: zelfde pid op twee hosts wordt geweigerd; dan "host:pid" als sleutel invoeren
        raise ValueError(f"pid {pid} zit in {len(hits)} opnames, verwacht precies 1")
    return hits[0]


def answers_match(got, rec, full):
    """Antwoorden aan clients gelijk? Een opname zonder antwoorden kan nooit 'gelijk' zijn."""
    body = (lambda a: a) if full else (lambda a: a.split(b"\r\n\r\n", 1)[-1])
    return bool(rec) and [body(a) for a in got] == [body(a) for a in rec]


def with_dep_times(out_sessions, dep_sessions):
    """Verzendtijden vervangen door de ontvangsttijd bij de afhankelijkheid (één klok voor alle services).

    Een verbinding hoort bij elkaar als beide kanten exact hetzelfde gesprek zagen; bij meerdere kandidaten de
    dichtste in tijd. De gebruikte verbinding wordt uit dep_sessions gehaald.
    """
    flip = {"send": "recv", "recv": "send"}
    result = []
    for s in out_sessions:
        talk = [(flip[k], d) for k, d, _ in s["segs"]]
        hits = [c for c in dep_sessions if [(k, d) for k, d, _ in c["segs"]] == talk]
        if not hits:
            raise ValueError("uitgaande verbinding niet teruggevonden in de opname van de afhankelijkheid")
        c = min(hits, key=lambda c: abs(c["segs"][0][2] - s["segs"][0][2]))
        dep_sessions.remove(c)
        segs = [(k, d, c["segs"][i][2] if k == "send" else t) for i, (k, d, t) in enumerate(s["segs"])]
        result.append(dict(s, segs=segs))
    return result


def proxy_conn(conn, pid, claims, seq, dep, diffs, lock, masks=(), service=None):
    """Eén verbinding van service pid naar de afhankelijkheid, via de proxy (een service mag er meerdere openen)."""
    def note(text):
        with lock:
            diffs.append(f"service {pid}{text}")

    conn = server_side_tls(conn)  # de service kan TLS praten (uitgaande TLS naar Redis)
    up = socket.create_connection(dep, timeout=10)
    if os.environ.get("DTR_DEP_TLS"):
        up = client_side_tls(up)
    try:
        buf = b""
        while True:
            chunk = conn.recv(65536)
            if not chunk:
                return
            buf += chunk
            clock = service.get("clock") if service else None
            port = conn.getpeername()[1]
            tags = service.get("tags") if service else None
            owner_of = lambda: owner_for(port, clock, tags)
            hit = claims.claim(buf, owner_of)
            if hit is True:
                continue  # verzoek nog niet compleet
            if hit is None:
                note(f": verzoek niet (meer) in de opname: {buf[:60]!r}"
                     + (" (de service praat TLS: zet dat uit voor de replay)" if buf.startswith(TLS_HELLO) else ""))
                return
            k, reply = hit
            if k is not None:
                seq.wait_turn(pid, k)
            up.sendall(buf)
            real = read_exact(up, len(reply), timeout=5) if reply else b""
            if masked(real, masks) != masked(reply, masks):
                i = first_diff(reply, real)
                note(f", antwoord {k}: opname {reply[max(0, i - 10):i + 30]!r}, echt {real[max(0, i - 10):i + 30]!r}")
            if k is not None:  # eerst tellen: na sendall kan de service al antwoorden en de replay al eindigen
                seq.advance(pid, k)
            conn.sendall(real)
            buf = b""
    except OSError as e:
        note(f": verbinding verbroken ({e})")
    finally:
        up.close()
        conn.close()


def first_time(session, kind):
    return next((t for k, _, t in session["segs"] if k == kind), session["start"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("opname", nargs="+", help="één opname per host")
    ap.add_argument("--service", action="append", required=True, help='"PID=commando met {port}"')
    ap.add_argument("--dep", required=True, help="host:poort van de echte afhankelijkheid")
    ap.add_argument("--dep-env", required=True, help="omgevingsvariabele waarmee de service de proxy-poort krijgt")
    ap.add_argument("--dep-pid", type=int, help="pid van de afhankelijkheid in de opname: volgorde op haar klok")
    ap.add_argument("--concurrent", action="store_true",
                    help="services met threads: inkomende verzoeken overlappend afvuren, zoals in de opname")
    ap.add_argument("--free", action="append", default=[],
                    help="verzoeken die deze tekst bevatten (bv. de handshake van een pool) tellen niet voor de volgorde")
    ap.add_argument("--mask", action="append", default=[], type=lambda m: re.compile(m.encode("latin-1"), re.S),
                    help="regex op bytes: wat matcht, telt niet mee bij het vergelijken van antwoorden van de afhankelijkheid")
    ap.add_argument("--init", help="commando dat de beginstand van de afhankelijkheid zet")
    ap.add_argument("--check", help="commando dat aan het eind de stand van de afhankelijkheid toont")
    ap.add_argument("--port", type=int, default=0, help="eerste poort voor de services (0 = vrije poorten)")
    ap.add_argument("--shim", help="pad naar replay_clock.so om de wandklok uit de opname te gebruiken")
    ap.add_argument("--no-order", action="store_true",
                    help="negatieve controle: de opnamevolgorde van gedeelde stappen (DtrSyncAuto) niet afdwingen")
    args = ap.parse_args()
    if args.shim and not os.path.exists(args.shim):
        ap.error(f"shim niet gevonden: {args.shim}")

    host, port = args.dep.rsplit(":", 1)
    dep = (host, int(port))
    recordings = [read_bin(p) for p in args.opname]
    dep_sessions = None
    if args.dep_pid:
        try:
            dep_events = pick_recording(recordings, args.dep_pid)
        except ValueError as e:
            ap.error(str(e))
        dep_sessions = [s for s in sessions_of(dep_events, args.dep_pid) if s["dir"] == "in"]
    services = []
    for i, spec in enumerate(args.service):
        pid, cmd = spec.split("=", 1)
        try:
            events = pick_recording(recordings, int(pid))
        except ValueError as e:
            ap.error(str(e))
        extra = {}
        sess = sessions_of(events, int(pid), extra)
        if not any(s["dir"] == "in" for s in sess):
            ap.error(f"service {pid} (en zijn kindprocessen): geen inkomende verbindingen in de opname")
        if uses_tls(sess):
            ap.error(f"service {pid}: {TLS_HINT}")
        if any(x["tls"] and x["dir"] == "out" for x in sess):
            print(f"service {pid}: {TLS_OUT_NOTE}")
        offset = next((e["len"] for e in events if e["kind"] == "clock"), None)
        out = [s for s in sess if s["dir"] == "out"]
        is_free = lambda data: any(f.encode() in data for f in args.free)
        own = out  # met de eigen klok, voor with_dep_times de verzendtijden vervangt
        if dep_sessions is not None:
            try:
                out = with_dep_times(out, dep_sessions)
            except ValueError as e:
                ap.error(f"service {pid}: {e}")
        reqs = []  # (req, reply, tai) in volgorde voor deze service, over al zijn uitgaande verbindingen
        for s, mine in zip(out, own):
            segs = s["segs"]
            for j, (kind, data, tai) in enumerate(segs):
                if kind == "send":
                    reply = segs[j + 1][1] if j + 1 < len(segs) and segs[j + 1][0] == "recv" else b""
                    reqs.append((data, reply, tai, mine["segs"][j][2], s.get("owner", {}).get(j)))
        reqs.sort(key=lambda r: r[2])
        free = [(r[0], r[1]) for r in reqs if is_free(r[0])]
        reqs = [r for r in reqs if not is_free(r[0])]
        own_sends = release_points(r[3] for r in reqs)
        # beurt-sleutels op de afhankelijkheidstijd: het I/O van een beurt staat in de volgorde van de afhankelijkheid
        # (with_dep_times), niet op de verzendtijd van de service
        to_dep = {r[3]: r[2] for r in reqs}
        services.append({"pid": int(pid), "cmd": cmd, "port": args.port + i if args.port else free_port(), "offset": offset,
                         "inbound": [s for s in sess if s["dir"] == "in"], "reqs": reqs, "free": free, "own_sends": own_sends,
                         "labeled": labeled(events, int(pid)),
                         "bgclk": extra.get("bg", {}), "dtrorder": extra.get("order", []),
                         "dtrtai": [to_dep.get(t, t) for t in extra.get("order_t", [])]})

    order = sorted(((r[2], s["pid"], k) for s in services for k, r in enumerate(s["reqs"])))
    seq = Sequencer([(pid, k) for _, pid, k in order])
    # Service met labels (node_tag.js, Go-race): de eigenaar van elk verzoek is bekend. Een inkomende verbinding komt dan vrij als de volgorde
    # bij haar eerste verzoek is (en niet op tijd): een event loop kan verzoeken in een andere volgorde versturen.
    where = {(pid, k): i for i, (_, pid, k) in enumerate(order)}
    for s in services:
        s["gate"] = {}
        if s["labeled"]:
            for k, r in enumerate(s["reqs"]):
                if r[4] is not None:
                    s["gate"][r[4]] = min(s["gate"].get(r[4], len(order)), where[(s["pid"], k)])
    print(f"opname: {len(services)} services, {len(order)} verzoeken naar de afhankelijkheid in totaal")

    use_clock = bool(args.shim) and all(s["offset"] is not None for s in services)
    if args.shim and not use_clock:
        print("geen klokrecord in elke opname: klok niet gevirtualiseerd")

    if args.init:
        subprocess.run(shlex.split(args.init), check=True, stdout=subprocess.DEVNULL)

    diffs, lock, procs = [], threading.Lock(), []
    coord = None
    if len(services) > 1 and not args.no_order and any(s["dtrorder"] for s in services):
        # gedeelde stappen over services heen: één volgorde op opnametijd, afgedwongen door de coördinator
        merged = sorted((t, si, bid) for si, s in enumerate(services) for t, bid in zip(s["dtrtai"], s["dtrorder"]))
        coord = SyncCoord([(si, bid) for _, si, bid in merged])
        print(f"volgorde over {len(services)} services: {len(merged)} gedeelde stappen")
    for si, s in enumerate(services):
        lsock = socket.socket()
        lsock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        lsock.bind(("127.0.0.1", 0))
        lsock.listen(4096)  # veel verzoeken tegelijk: een kleine wachtrij laat verbindingen seconden wachten
        claims = Claims([(r[0], r[1], r[4]) for r in s["reqs"]], s["free"])

        def accept_loop(lsock=lsock, pid=s["pid"], claims=claims, service=s):
            while True:
                conn, _ = lsock.accept()
                threading.Thread(target=proxy_conn, args=(conn, pid, claims, seq, dep, diffs, lock, args.mask, service),
                                 daemon=True).start()

        threading.Thread(target=accept_loop, daemon=True).start()
        s["clock"] = None
        s["tags"] = Tags()  # eigen labelkanaal per service: clientpoorten kunnen tussen services hergebruikt worden
        s["tags"].expect = s["labeled"]
        s["dates"] = DateSlots()
        s["clock_slots"] = ClockSlots()  # klokwaarden per verbinding (go_clock-overlay)
        for bg_id, vals in s["bgclk"].items():  # achtergrond-goroutines: eigen klokstroom en de opnamevolgorde
            s["clock_slots"].bg(bg_id, vals)
        s["clock_slots"].order(s["dtrorder"])
        env = dict(os.environ, **{args.dep_env: str(lsock.getsockname()[1]), "DTR_TAG_ADDR": s["tags"].addr,
                                  "DTR_DATE_FILE": s["dates"].path, "DTR_NOPLAIN": "1",
                                  "DTR_CLOCK_SLOT_DIR": s["clock_slots"].dir, "DTR_BG_DIR": s["clock_slots"].dir,
                                  "DTR_ORDER_FILE": s["clock_slots"].order_path})
        if coord:
            env.update(DTR_SYNC_ADDR=coord.addr, DTR_SYNC_SVC=str(si))
        if args.no_order:
            env.pop("DTR_ORDER_FILE", None)
        if use_clock:
            s["clock"] = Clock(s["offset"])
            s["clock"].set_tai(s["inbound"][0]["start"] if s["inbound"] else 0)
            env.update(LD_PRELOAD=os.path.abspath(args.shim), REPLAY_CLOCK_FILE=s["clock"].path)
        procs.append(start_service(s["cmd"].format(port=s["port"]), env))
    notes = wait_started(procs, [s["port"] for s in services])
    dead = [f"service {s['pid']}: {n}" for s, n in zip(services, notes) if n]
    if dead:
        for p in procs:
            p.terminate()
        print(*dead, sep="\n")
        print("CLUSTER-REPLAY MISLUKT")
        return 1

    answers = {}

    def inbound_order(s):
        if args.concurrent:  # volgorde van binnenkomen
            return sorted(s["inbound"], key=lambda x: first_time(x, "recv"))
        return turn_order(s["inbound"], s["dtrorder"]) or served_order(s["inbound"])

    def talk(s, sess, got, sent_first):
        """Eén inkomende verbinding afspelen; got krijgt de antwoorden."""
        c, segs = sent_first
        try:
            for j, (kind, data, tai) in enumerate(segs):
                if kind == "recv":
                    if j:  # het eerste stuk is al verstuurd
                        send(s, c, sess, j)
                else:
                    answer = read_exact(c, len(data), timeout=20)
                    if answer != data:  # de rest ook lezen, anders lijkt een langer antwoord afgekapt
                        answer += read_exact(c, 65536, timeout=0.2)
                    got.append(answer)
        except OSError as e:
            with lock:
                diffs.append(f"service {s['pid']}: client verbroken ({e})")
        s["tags"].unbind(c.getsockname()[1], sess["start"])
        c.close()

    def send(s, c, sess, j):
        segs = sess["segs"]
        if s["clock"]:  # de opgenomen kloklezingen, anders het moment waarop de service toen antwoordde
            s["clock"].clients[c.getsockname()[1]] = sess["start"]
            s["clock"].set_tai(segs[j + 1][2] if j + 1 < len(segs) else segs[j][2], c.getsockname()[1],
                               sess.get("reads", {}).get(j + 1))
        c.sendall(segs[j][1])

    def clients(s):
        results, running = [], []
        for sess in inbound_order(s):
            if args.concurrent:
                # pas versturen als de service net zoveel verzoeken deed als toen dit verzoek binnenkwam
                seq.wait_done(s["pid"], bisect.bisect_left(s["own_sends"], first_time(sess, "recv")))
            got = []
            results.append(got)
            try:
                c = connect_service(s["port"], sess, 20)
                s["tags"].bind(c.getsockname()[1], sess["start"])
                s["dates"].set(c.getsockname()[1], recorded_date(sess))
                s["clock_slots"].set(c.getsockname()[1], sess.get("clock", []), sess.get("idx"))
                if sess["segs"][0][0] == "recv":
                    send(s, c, sess, 0)
            except OSError as e:
                with lock:
                    diffs.append(f"service {s['pid']}: client kon niet versturen ({e})")
                continue
            t = threading.Thread(target=talk, args=(s, sess, got, (c, sess["segs"])))
            t.start()
            running.append(t)
            if not args.concurrent:
                t.join()
        for t in running:
            t.join()
        answers[s["pid"]] = [a for got in results for a in got]

    threads = [threading.Thread(target=clients, args=(s,)) for s in services]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for p in procs:
        p.terminate()

    print(f"verzoeken in opnamevolgorde doorgelaten: {seq.pos} van {len(order)}")
    if coord and coord.skipped:
        diffs.append(f"{coord.skipped} gedeelde stappen over services heen kwamen niet binnen (overgeslagen)")
    if seq.skipped:
        diffs.append(f"{seq.skipped} verzoeken uit de opname kwamen niet op hun beurt binnen (overgeslagen)")
    if seq.late:
        print(f"{seq.late} verzoeken kwamen pas nadat hun beurt was overgeslagen")
    if seq.pos < len(order):  # geen afhankelijkheden in de opname is geen fout (bv. Go-service met klok-overlay)
        diffs.append(f"niet alle verzoeken naar de afhankelijkheid afgespeeld: {seq.pos} van {len(order)}")
    for s in services:
        got = answers.get(s["pid"], [])
        rec = [seg[1] for sess in inbound_order(s) for seg in sess["segs"] if seg[0] == "send"]
        bodies = [a.split(b"\r\n\r\n", 1)[-1] for a in got]
        same = answers_match(got, rec, use_clock)
        what = "volledig, met headers" if use_clock else "body"
        print(f"service {s['pid']}: antwoorden aan clients ({what}) {'gelijk aan'if same else 'WIJKEN AF van'} de opname"
              f" ({dict((b.decode(errors='replace'), bodies.count(b)) for b in set(bodies))})")
        if not same:
            wanted = [a.split(b"\r\n\r\n", 1)[-1] for a in rec]
            wrong = sum(x != y for x, y in zip(wanted, bodies)) + abs(len(wanted) - len(bodies))
            same_set = sorted(bodies) == sorted(wanted)
            diffs.append(f"service {s['pid']}: antwoorden aan clients wijken af, {wrong} van {len(wanted)} bodies anders"
                         + (" (in totaal dezelfde bodies, anders verdeeld)" if wrong and same_set else
                            " (alleen headers)" if not wrong else ""))
            cut = (lambda a: a) if use_clock else (lambda a: a.split(b"\r\n\r\n", 1)[-1])  # zelfde maat als hierboven
            i, x, y = next(((i, cut(x), cut(y)) for i, (x, y) in enumerate(zip(rec, got)) if cut(x) != cut(y)),
                           (len(got), b"", b""))
            j = max(0, first_diff(x, y) - 20)
            diffs.append(f"  eerste afwijkende antwoord ({i}): opname {x[j:j + 50]!r}, replay {y[j:j + 50]!r}")
    if args.check:
        print("stand van de afhankelijkheid na de replay:",
              subprocess.run(shlex.split(args.check), capture_output=True, text=True).stdout.strip())
    for d in diffs[:8]:
        print("  " + d)
    print("CLUSTER-REPLAY IDENTIEK" if not diffs else f"CLUSTER-REPLAY WIJKT AF ({sum(not d.startswith('  ') for d in diffs)} verschillen)")
    return 0 if not diffs else 1


if __name__ == "__main__":
    sys.exit(main())
