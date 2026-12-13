"""Cluster replay: replay several services at the same time against their real, shared dependency.

Between each service and the dependency (e.g. Redis) sits a proxy that:
- checks that the service sends the request it sent in the recording (bytes, protocol independent);
- lets the requests of all services through only in the order of the recording, so the dependency executes them
  in the same order (the interleaving between services is thus replayed);
- compares the answers of the real dependency with the recording (diverging state becomes visible).
The incoming requests of clients come from the recording.

Clock (--shim path/to/replay_clock.so): each service gets its own clock file with the wall clock time of the
recording; then the answers to clients are compared byte for byte (including the Date header), otherwise only the body.

A service may open several connections to the dependency: requests are recognised by content.
With --free TEXT (e.g. SETINFO) connection handshakes fall outside the order: a pool does not open the same number
of connections every run. With --concurrent (threaded services) incoming requests are fired overlapping. The shim
gives every thread or child process the clock of the request it read; only with an event loop or Go can headers differ.

Random bytes in an answer of the dependency are masked with --mask, e.g. the session key of
PostgreSQL: --mask 'K\\x00\\x00\\x00\\x0c.{8}'

Limits: the initial state of the dependency is not in the recording (give it with --init) and all
outgoing connections of a service go to the same dependency.

Several hosts: give one recording per host. The order between hosts comes from the TAI times, so it is only as
accurate as the clock synchronisation (NTP: order of milliseconds). If the dependency itself was recorded, give
--dep-pid: the order then comes from its receive times (one clock).

Usage:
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
    """Keeps track of which request (service, sequence number) in the recording is next."""

    def __init__(self, order):
        self.order = order  # list (pid, k) in recorded order
        self.index = {item: i for i, item in enumerate(order)}
        self.pos = 0
        self.done = collections.Counter()  # per service: number of requests let through
        self.cond = threading.Condition()
        self.stalled = False
        self.skipped = 0  # recorded requests that never got their turn
        self.late = 0  # requests that only arrived after their turn had been skipped

    def _wait(self, ready, timeout):
        """Wait until ready(). After timeout seconds without any progress the replay is stuck: then every following
        wait fails at once, instead of letting every request sit out the full timeout again."""
        with self.cond:
            while not ready() and not self.stalled:
                pos = self.pos
                if not self.cond.wait_for(lambda: ready() or self.stalled or self.pos != pos, timeout=timeout):
                    self.stalled = True
                    if self.pos < len(self.order):
                        print(f"stuck at position {self.pos}: waiting for (service, request) {self.order[self.pos]}",
                              file=sys.stderr, flush=True)
                    self.cond.notify_all()
            return ready()

    def wait_turn(self, pid, k, timeout=20):
        """Wait until it is this request's turn. If there is no progress within timeout seconds, the order is waiting
        for a request that does not come (any more): the missing requests are skipped (and reported), so the
        replay continues instead of hanging. A request that arrives after being skipped goes through at once."""
        idx = self.index.get((pid, k))
        with self.cond:
            while idx is not None and idx > self.pos:
                pos = self.pos
                if not self.cond.wait_for(lambda: self.pos != pos, timeout=timeout):
                    self.skipped += idx - self.pos
                    print(f"skipped: recording position {self.pos} to {idx - 1} did not arrive", file=sys.stderr, flush=True)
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
    """Order of shared steps across services (go_clock/bg, DtrSyncAuto).

    Every service requests a turn (WANT svc id) and only gets it as GO, in the recorded order over all services. The
    turn is done when the service sends DONE; then the next one goes. If the next turn stalls (the service does not
    request it, e.g. a turn that was in the recording but does not come in the replay), it is skipped and reported
    after SKIP_AFTER seconds, like Sequencer does for requests to the dependency.
    """
    SKIP_AFTER = 2.0

    def __init__(self, entries):
        self.entries = entries  # [(svc, id)] in recorded order
        self.pos, self.busy, self.skipped = 0, False, 0
        self.pending = collections.defaultdict(collections.deque)  # (svc, id) -> [address]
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

    def grant(self):  # caller holds the lock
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
                    print(f"turn {self.entries[self.pos]} did not arrive (skipped)", file=sys.stderr, flush=True)
                    self.pos += 1
                    self.skipped += 1
                    self.moved = time.monotonic()
                    self.grant()


def release_points(own_times):
    """own_times: own send times of the requests of a service, in the order in which they are let through.
    The result is increasing: bisect(result, t) = number of requests at the front that were all sent before t.
    Demanding more for an incoming request could get stuck if the dependency read requests of different
    connections in a different order than they were sent."""
    return list(itertools.accumulate(own_times, max))


class Claims:
    """The recorded requests of one service, claimable by content over any connection.

    reqs: (request, answer) or (request, answer, owner). Identical requests (same bytes) go to their
    owner (the incoming request they were made for), and otherwise in recorded order.
    """

    def __init__(self, reqs, free=()):
        self.table = collections.defaultdict(collections.deque)
        self.free = dict(free)  # request -> answer: outside the order, as often as the service wants
        for k, (req, reply, *owner) in enumerate(reqs):
            self.table[req].append((k, reply, owner[0] if owner else None))
        self.lock = threading.Lock()

    def claim(self, buf, owner_of=None):
        """(k, answer) if buf is exactly a request not yet claimed (k is None for a free request);
        True if more bytes are needed. owner_of is only called if a request is really claimed."""
        # the owner may wait for a label: that happens outside the lock, otherwise it blocks all other connections
        owner = owner_of() if owner_of and self.table.get(buf) and buf not in self.free else None
        with self.lock:
            if buf in self.free:
                return None, self.free[buf]
            if self.table.get(buf):
                return take(self.table[buf], owner)[:2]
            open_reqs = [req for req, q in self.table.items() if q] + list(self.free)
            return True if any(req.startswith(buf) for req in open_reqs) else None


def masked(data, masks):
    """Mask away bytes that differ in every run (e.g. a random session key) before comparing."""
    for m in masks:
        data = m.sub(b"<mask>", data)
    return data


def pick_recording(recordings, pid):
    """The recording (host) that contains this pid."""
    hits = [ev for ev in recordings if any(e["pid"] == pid for e in ev)]
    if len(hits) != 1:  # shortcut: the same pid on two hosts is refused; then enter "host:pid" as the key
        raise ValueError(f"pid {pid} is in {len(hits)} recordings, expected exactly 1")
    return hits[0]


def answers_match(got, rec, full):
    """Answers to clients equal? A recording without answers can never be 'equal'."""
    body = (lambda a: a) if full else (lambda a: a.split(b"\r\n\r\n", 1)[-1])
    return bool(rec) and [body(a) for a in got] == [body(a) for a in rec]


def with_dep_times(out_sessions, dep_sessions):
    """Replace send times with the receive time at the dependency (one clock for all services).

    A connection belongs together if both sides saw exactly the same conversation; with several candidates the
    closest in time. The used connection is taken out of dep_sessions.
    """
    flip = {"send": "recv", "recv": "send"}
    result = []
    for s in out_sessions:
        talk = [(flip[k], d) for k, d, _ in s["segs"]]
        hits = [c for c in dep_sessions if [(k, d) for k, d, _ in c["segs"]] == talk]
        if not hits:
            raise ValueError("outgoing connection not found in the recording of the dependency")
        c = min(hits, key=lambda c: abs(c["segs"][0][2] - s["segs"][0][2]))
        dep_sessions.remove(c)
        segs = [(k, d, c["segs"][i][2] if k == "send" else t) for i, (k, d, t) in enumerate(s["segs"])]
        result.append(dict(s, segs=segs))
    return result


def proxy_conn(conn, pid, claims, seq, dep, diffs, lock, masks=(), service=None):
    """One connection from service pid to the dependency, through the proxy (a service may open several)."""
    def note(text):
        with lock:
            diffs.append(f"service {pid}{text}")

    conn = server_side_tls(conn)  # the service may speak TLS (outgoing TLS to Redis)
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
                continue  # request not complete yet
            if hit is None:
                note(f": request not (any more) in the recording: {buf[:60]!r}"
                     + (" (the service speaks TLS: turn that off for replay)" if buf.startswith(TLS_HELLO) else ""))
                return
            k, reply = hit
            if k is not None:
                seq.wait_turn(pid, k)
            up.sendall(buf)
            real = read_exact(up, len(reply), timeout=5) if reply else b""
            if masked(real, masks) != masked(reply, masks):
                i = first_diff(reply, real)
                note(f", antwoord {k}: opname {reply[max(0, i - 10):i + 30]!r}, echt {real[max(0, i - 10):i + 30]!r}")
            if k is not None:  # count first: after sendall the service can already answer and the replay can already end
                seq.advance(pid, k)
            conn.sendall(real)
            buf = b""
    except OSError as e:
        note(f": connection broken ({e})")
    finally:
        up.close()
        conn.close()


def first_time(session, kind):
    return next((t for k, _, t in session["segs"] if k == kind), session["start"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("opname", nargs="+", help="one recording per host")
    ap.add_argument("--service", action="append", required=True, help='"PID=command with {port}"')
    ap.add_argument("--dep", required=True, help="host:port of the real dependency")
    ap.add_argument("--dep-env", required=True, help="environment variable through which the service gets the proxy port")
    ap.add_argument("--dep-pid", type=int, help="pid of the dependency in the recording: order on its clock")
    ap.add_argument("--concurrent", action="store_true",
                    help="threaded services: fire incoming requests overlapping, as in the recording")
    ap.add_argument("--free", action="append", default=[],
                    help="requests containing this text (e.g. a pool handshake) do not count for the order")
    ap.add_argument("--mask", action="append", default=[], type=lambda m: re.compile(m.encode("latin-1"), re.S),
                    help="regex on bytes: what matches does not count when comparing answers of the dependency")
    ap.add_argument("--init", help="command that sets the initial state of the dependency")
    ap.add_argument("--check", help="command that shows the state of the dependency at the end")
    ap.add_argument("--port", type=int, default=0, help="first port for the services (0 = free ports)")
    ap.add_argument("--shim", help="path to replay_clock.so to use the wall clock of the recording")
    ap.add_argument("--no-order", action="store_true",
                    help="negative control: do not enforce the recorded order of shared steps (DtrSyncAuto)")
    args = ap.parse_args()
    if args.shim and not os.path.exists(args.shim):
        ap.error(f"shim not found: {args.shim}")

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
            ap.error(f"service {pid} (and its child processes): no incoming connections in the recording")
        if uses_tls(sess):
            ap.error(f"service {pid}: {TLS_HINT}")
        if any(x["tls"] and x["dir"] == "out" for x in sess):
            print(f"service {pid}: {TLS_OUT_NOTE}")
        offset = next((e["len"] for e in events if e["kind"] == "clock"), None)
        out = [s for s in sess if s["dir"] == "out"]
        is_free = lambda data: any(f.encode() in data for f in args.free)
        own = out  # with its own clock, before with_dep_times replaces the send times
        if dep_sessions is not None:
            try:
                out = with_dep_times(out, dep_sessions)
            except ValueError as e:
                ap.error(f"service {pid}: {e}")
        reqs = []  # (req, reply, tai) in order for this service, over all its outgoing connections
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
        # turn keys on the dependency time: the I/O of a turn sits in the order of the dependency
        # (with_dep_times), not on the send time of the service
        to_dep = {r[3]: r[2] for r in reqs}
        services.append({"pid": int(pid), "cmd": cmd, "port": args.port + i if args.port else free_port(), "offset": offset,
                         "inbound": [s for s in sess if s["dir"] == "in"], "reqs": reqs, "free": free, "own_sends": own_sends,
                         "labeled": labeled(events, int(pid)),
                         "bgclk": extra.get("bg", {}), "dtrorder": extra.get("order", []),
                         "dtrtai": [to_dep.get(t, t) for t in extra.get("order_t", [])]})

    order = sorted(((r[2], s["pid"], k) for s in services for k, r in enumerate(s["reqs"])))
    seq = Sequencer([(pid, k) for _, pid, k in order])
    # Service with labels (node_tag.js, Go race): the owner of every request is known. An incoming connection is then
    # released when the order is at its first request (and not on time): an event loop can send requests in another order.
    where = {(pid, k): i for i, (_, pid, k) in enumerate(order)}
    for s in services:
        s["gate"] = {}
        if s["labeled"]:
            for k, r in enumerate(s["reqs"]):
                if r[4] is not None:
                    s["gate"][r[4]] = min(s["gate"].get(r[4], len(order)), where[(s["pid"], k)])
    print(f"recording: {len(services)} services, {len(order)} requests to the dependency in total")

    use_clock = bool(args.shim) and all(s["offset"] is not None for s in services)
    if args.shim and not use_clock:
        print("no clock record in every recording: clock not virtualised")

    if args.init:
        subprocess.run(shlex.split(args.init), check=True, stdout=subprocess.DEVNULL)

    diffs, lock, procs = [], threading.Lock(), []
    coord = None
    if len(services) > 1 and not args.no_order and any(s["dtrorder"] for s in services):
        # shared steps across services: one order on recording time, enforced by the coordinator
        merged = sorted((t, si, bid) for si, s in enumerate(services) for t, bid in zip(s["dtrtai"], s["dtrorder"]))
        coord = SyncCoord([(si, bid) for _, si, bid in merged])
        print(f"order across {len(services)} services: {len(merged)} shared steps")
    for si, s in enumerate(services):
        lsock = socket.socket()
        lsock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        lsock.bind(("127.0.0.1", 0))
        lsock.listen(4096)  # many requests at once: a small backlog makes connections wait for seconds
        claims = Claims([(r[0], r[1], r[4]) for r in s["reqs"]], s["free"])

        def accept_loop(lsock=lsock, pid=s["pid"], claims=claims, service=s):
            while True:
                conn, _ = lsock.accept()
                threading.Thread(target=proxy_conn, args=(conn, pid, claims, seq, dep, diffs, lock, args.mask, service),
                                 daemon=True).start()

        threading.Thread(target=accept_loop, daemon=True).start()
        s["clock"] = None
        s["tags"] = Tags()  # own label channel per service: client ports can be reused between services
        s["tags"].expect = s["labeled"]
        s["dates"] = DateSlots()
        s["clock_slots"] = ClockSlots()  # clock values per connection (go_clock overlay)
        for bg_id, vals in s["bgclk"].items():  # background goroutines: own clock stream and the recorded order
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
        print("CLUSTER-REPLAY FAILED")
        return 1

    answers = {}

    def inbound_order(s):
        if args.concurrent:  # order of arrival
            return sorted(s["inbound"], key=lambda x: first_time(x, "recv"))
        return turn_order(s["inbound"], s["dtrorder"]) or served_order(s["inbound"])

    def talk(s, sess, got, sent_first):
        """Replay one incoming connection; got receives the answers."""
        c, segs = sent_first
        try:
            for j, (kind, data, tai) in enumerate(segs):
                if kind == "recv":
                    if j:  # the first piece has been sent already
                        send(s, c, sess, j)
                else:
                    answer = read_exact(c, len(data), timeout=20)
                    if answer != data:  # read the rest too, otherwise a longer answer looks truncated
                        answer += read_exact(c, 65536, timeout=0.2)
                    got.append(answer)
        except OSError as e:
            with lock:
                diffs.append(f"service {s['pid']}: client disconnected ({e})")
        s["tags"].unbind(c.getsockname()[1], sess["start"])
        c.close()

    def send(s, c, sess, j):
        segs = sess["segs"]
        if s["clock"]:  # the recorded clock reads, otherwise the moment the service answered back then
            s["clock"].clients[c.getsockname()[1]] = sess["start"]
            s["clock"].set_tai(segs[j + 1][2] if j + 1 < len(segs) else segs[j][2], c.getsockname()[1],
                               sess.get("reads", {}).get(j + 1))
        c.sendall(segs[j][1])

    def clients(s):
        results, running = [], []
        for sess in inbound_order(s):
            if args.concurrent:
                # only send once the service has made as many requests as when this request came in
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
                    diffs.append(f"service {s['pid']}: client could not send ({e})")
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

    print(f"requests let through in recorded order: {seq.pos} of {len(order)}")
    if coord and coord.skipped:
        diffs.append(f"{coord.skipped} shared steps across services did not arrive (skipped)")
    if seq.skipped:
        diffs.append(f"{seq.skipped} requests from the recording did not arrive on their turn (skipped)")
    if seq.late:
        print(f"{seq.late} requests only arrived after their turn had been skipped")
    if seq.pos < len(order):  # no dependencies in the recording is not an error (e.g. Go service with clock overlay)
        diffs.append(f"not all requests to the dependency replayed: {seq.pos} of {len(order)}")
    for s in services:
        got = answers.get(s["pid"], [])
        rec = [seg[1] for sess in inbound_order(s) for seg in sess["segs"] if seg[0] == "send"]
        bodies = [a.split(b"\r\n\r\n", 1)[-1] for a in got]
        same = answers_match(got, rec, use_clock)
        what = "full, with headers" if use_clock else "body"
        print(f"service {s['pid']}: answers to clients ({what}) {'equal to'if same else 'DIFFER from'} the recording"
              f" ({dict((b.decode(errors='replace'), bodies.count(b)) for b in set(bodies))})")
        if not same:
            wanted = [a.split(b"\r\n\r\n", 1)[-1] for a in rec]
            wrong = sum(x != y for x, y in zip(wanted, bodies)) + abs(len(wanted) - len(bodies))
            same_set = sorted(bodies) == sorted(wanted)
            diffs.append(f"service {s['pid']}: answers to clients differ, {wrong} of {len(wanted)} bodies different"
                         + (" (same bodies in total, distributed differently)" if wrong and same_set else
                            " (headers only)" if not wrong else ""))
            cut = (lambda a: a) if use_clock else (lambda a: a.split(b"\r\n\r\n", 1)[-1])  # same measure as above
            i, x, y = next(((i, cut(x), cut(y)) for i, (x, y) in enumerate(zip(rec, got)) if cut(x) != cut(y)),
                           (len(got), b"", b""))
            j = max(0, first_diff(x, y) - 20)
            diffs.append(f"  first differing answer ({i}): recorded {x[j:j + 50]!r}, replay {y[j:j + 50]!r}")
    if args.check:
        print("state of the dependency after the replay:",
              subprocess.run(shlex.split(args.check), capture_output=True, text=True).stdout.strip())
    for d in diffs[:8]:
        print("  " + d)
    print("CLUSTER-REPLAY IDENTICAL" if not diffs else f"CLUSTER-REPLAY DIFFERS ({sum(not d.startswith('  ') for d in diffs)} differences)")
    return 0 if not diffs else 1


if __name__ == "__main__":
    sys.exit(main())
