"""Protocol-independent replay of one service from a recorder recording.

The service runs again; the outside world is replayed from the recording, per connection as a byte stream:
- Outgoing connections (the service opens a socket): a stub accepts the connection. What the service
  sends is compared with the recording; what the service received back then, the stub sends back.
- Incoming connections (the service accepts): the replay plays the client. What the service received then
  is sent; what the service sent then is read and compared.
Consecutive pieces in the same direction are merged, so it does not matter how the service splits its
bytes over write/send calls. The protocol (HTTP, Redis, ...) is irrelevant to the replay.

Matching outgoing connections (--match):
- order (default): the k-th outgoing connection in the replay = the k-th in the recording. Strict: every difference
  in bytes or order counts. For services that handle one request at a time.
- content: every request gets the recorded answer to that same request, across all connections.
  Identical requests get their answers in recorded order. For services with several threads and a connection
  pool; differences are counted per request at the end (number of times in recording and in replay).

Clock (--shim path/to/replay_clock.so): the service gets the wall clock time of the recording through LD_PRELOAD.
If the clock reads were recorded too (the service ran with the same shim and RECORD_CLOCK_FILE=
RECORDING.bin.clock), every request gets exactly those values back. Otherwise the replay sets the clock to the moment
the service answered back then, and for example a Date header can differ by a second.

Usage:
  python3 replay.py RECORDING.bin --pid PID --cmd "python3 race_app.py {port}" --env REDIS_PORT={stub}
                    [--match content] [--shim ./replay_clock.so]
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
    """The latest entries of a time-sorted list [(tai, x)], from since, newest first."""
    for tai, x in reversed(entries):
        if tai < since:
            return
        yield x


def note_reads(s, clock, busy):
    """What clocks the answering thread read between the request and (the last piece of) this answer.

    shortcut: if that thread also served another client meanwhile (event loop, e.g. Node), the reads cannot be
    assigned; then no reads, and the replay sets the clock to the answer moment.
    """
    since, seg = s["segs"][-2][2], len(s["segs"]) - 1
    values = list(since_tai(clock, since))[::-1]
    if any(other is not s for other in since_tai(busy, since)):
        s["reads"].pop(seg, None)
    elif values:
        s["reads"][seg] = values


def labeled(events, pid):
    """Did this service send labels (DTRTAG: node_tag.js, or the Go race with labels)? Then the replay waits per request
    for the label instead of guessing from the clock or the order."""
    return any(e["pid"] == pid and e["kind"] == "send" and e["data"].startswith(b"DTRTAG ") for e in events)


def note_owners(busy, asked):
    """For which incoming request did the service make each request to a dependency? Sets connection["owner"][segment]
    to the "start" of that incoming connection.

    Only for threads that serve their clients one after the other: with an event loop (overlap) it cannot be told.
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
    """Take from a queue of identical requests the one of this owner (incoming request), otherwise the oldest."""
    if owner is not None:
        for i, item in enumerate(queue):
            if item[-1] == owner:
                del queue[i]
                return item
    return queue.popleft()


class Tags:
    """Live labels from node_tag.js during the replay: which client port belongs to which outgoing port.

    One queue per outgoing port: every request consumes the next label of its port. That way a request never
    hears the label of an earlier connection on the same (reused) port. If expect is set (the recording has
    labels of this service) and the service sent a DTRHELLO in this replay (so it labels now too), we wait
    up to 2 s for a label; otherwise not. Without that second condition the replay waits 2 s per request for a
    service that only labels while recording (tag.go with TAG=1).
    """

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 22)  # many labels at once
        self.sock.bind(("127.0.0.1", 0))
        self.addr = "127.0.0.1:%d" % self.sock.getsockname()[1]
        self.out, self.inbound, self.expect = {}, {}, False  # outgoing port -> queue of client ports
        self.hello = False  # DTRHELLO received: the service labels in this replay too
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
        """Client port of the replay for the recorded incoming connection with this start."""
        with self.lock:
            self.inbound[client_port] = start

    def unbind(self, client_port, start):
        """Connection closed: the port can be reused at once (the service closes first), so release it only here."""
        with self.lock:
            if self.inbound.get(client_port) == start:
                del self.inbound[client_port]

    def owner_next(self, out_port):
        """For which recorded incoming request does the service make this request on this outgoing port? Consumes one label.
        None if unknown."""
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
    """Connections of a process and its child processes: list of
    {'dir', 'segs': [(kind, bytes, tai)], 'complete', 'start'}.

    An inherited socket is the same connection on both sides: what parent and child do on it is merged.
    """
    family, open_fds, found = {pid}, {}, []  # open_fds: (process, fd) -> connection
    clock = collections.defaultdict(list)  # (process, thread) -> clock reads [(tai, value)]
    pending = {}  # (process, outgoing fd) -> incoming connection the next request is for (node_tag.js)
    busy = collections.defaultdict(list)  # (process, thread) -> traffic with clients [(tai, connection)]
    asked = []  # requests to a dependency: (connection, segment, (process, thread), tai)
    order_refs = []  # shared steps in recorded order: ("b", bg id) or ("c", connection) (go_clock/bg, DtrSyncAuto)
    turn_begin, turn_first = {}, {}  # per process: running turn, and the time of the first outgoing I/O in it
    for e in events:
        p, k, fd = e["pid"], e["kind"], e["fd"]
        if k == "fork":
            if p != pid:  # a reused pid no longer belongs to the family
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
            turn_first[p] = e["tai"]  # first outgoing I/O inside the turn: the turn sits in the order at this moment
        if k == "send" and e["data"].startswith(b"DTRSYNCB "):  # start of a turn (dtr_order.go, recording only)
            turn_begin[p] = e["data"].split()[1]
            turn_first.pop(p, None)
            continue
        if k == "send" and e["data"].startswith(b"DTRTLS "):  # node_tag.js: this connection is TLS, content comes as DTRPLAIN
            fd_tls = int(e["data"].split()[1])
            if (p, fd_tls) in open_fds:
                open_fds[p, fd_tls]["segs"].clear()  # drop the encrypted handshake from before the marker
                open_fds[p, fd_tls]["tls"] = open_fds[p, fd_tls]["plain"] = True
            continue
        if k == "send" and e["data"].startswith(b"DTRPLAIN "):  # decrypted content from node_tag.js (exact kernel time)
            head, _, body = e["data"].partition(b"\n")
            _, dirc, fd_p, _ = head.split()
            key = p, int(fd_p)
            if key in open_fds:
                conn = open_fds[key]
                if not conn.get("plain"):  # first decrypted piece: drop the encrypted handshake before it
                    conn["segs"].clear()
                    conn["tls"] = conn["plain"] = True
                kind = "recv" if dirc == b"R" else "send"
                if conn["segs"] and conn["segs"][-1][0] == kind:
                    conn["segs"][-1] = (kind, conn["segs"][-1][1] + body, conn["segs"][-1][2])
                else:
                    conn["segs"].append((kind, body, e["tai"]))
            continue
        if k == "send" and e["data"].startswith(b"DTRCLK bg"):  # clock of a background goroutine (no connection)
            parts = e["data"].split()
            if extra is not None and len(parts) >= 5:
                extra.setdefault("bg", collections.defaultdict(list))[int(parts[1][2:])].extend(int(x) for x in parts[2:5])
            continue
        if k == "send" and e["data"].startswith(b"DTRSYNC "):  # turn of a shared step: b<bg id> or c<fd>
            parts = e["data"].split()
            # key of the turn: the first outgoing I/O inside the turn (that decides the order of the dependency),
            # otherwise the end of the turn
            key_tai = turn_first.pop(p, e["tai"])
            turn_begin.pop(p, None)
            if extra is not None and len(parts) >= 2:
                if parts[1][:1] == b"b":
                    order_refs.append(("b", int(parts[1][1:]), key_tai))
                elif parts[1][:1] == b"c" and (p, int(parts[1][1:])) in open_fds:
                    order_refs.append(("c", open_fds[p, int(parts[1][1:])], key_tai))
            continue
        if k == "send" and e["data"].startswith(b"DTRCLK "):  # clock of the Go overlay: sec nsec mono per call
            parts = e["data"].split()
            if len(parts) >= 5 and (p, int(parts[1])) in open_fds:
                open_fds[p, int(parts[1])].setdefault("clock", []).extend(int(x) for x in parts[2:5])
            continue
        if k == "send" and e["data"].startswith(b"DTRHELLO"):  # warm-up of node_tag.js (UDP): not traffic
            continue
        if k == "send" and e["data"].startswith(b"DTRTAG "):  # label from node_tag.js: do not count as traffic
            parts = e["data"].split()
            if len(parts) >= 5 and (p, int(parts[3])) in open_fds:
                inbound, out = open_fds[p, int(parts[3])], open_fds.get((p, int(parts[1])))
                # a new connection: the data may have been sent before the label (label on 'connect')
                # no time window: the label can arrive after the write (measured: 5.4 ms); the last unlinked
                # send piece on the same connection is then still that request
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
                s["complete"] = False  # content truncated: this connection cannot be replayed exactly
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
            # from here on decrypted content; the plaintext preamble (PostgreSQL, STARTTLS) belongs to
            # setting up TLS and is dropped
            open_fds[p, fd]["segs"].clear()
            open_fds[p, fd]["tls"] = True
        elif k == "close":
            open_fds.pop((p, fd), None)
    note_owners(busy, asked)
    res = sorted((s for s in found if s["segs"] and not is_netlink(s)), key=lambda s: s["start"])
    for i, s in enumerate(res):
        s["idx"] = i  # the number of the connection in the replay (also for the clock overlay: <port>.idx)
    if extra is not None:
        # turn ids: bg id as is, connection as 1000 + number. Connections that are not in res are dropped.
        kept = [r for r in order_refs if r[0] == "b" or "idx" in r[1]]
        extra["order"] = [r[1] if r[0] == "b" else 1000 + r[1]["idx"] for r in kept]
        extra["order_t"] = [r[2] for r in kept]  # recorded time per turn: for the order across services
    return res


def is_netlink(sess):
    """An outgoing netlink connection (e.g. the JVM asking for network interfaces) is not a dependency: the
    first message sent starts with a netlink header whose length field equals the message length."""
    if sess["dir"] != "out" or not sess["segs"] or sess["segs"][0][0] != "send":
        return False
    data = sess["segs"][0][1]
    return len(data) >= 16 and struct.unpack_from("<I", data)[0] == len(data)


TLS_HELLO = b"\x16\x03"
TLS_HINT = ("connection with TLS that was not recorded decrypted (that only works with a libssl that works on the "
            "socket itself: not Node, Go or Java). Turn TLS between these parties off for recording and replay")
TLS_OUT_NOTE = ("outgoing TLS was recorded decrypted and is replayed in plaintext; during replay the service must send "
                "plaintext to the dependency (e.g. DEP_PLAIN=1 in race_redis_tls.js)")


def connect_service(port, sess, timeout):
    """Connection of the replayed client with the service; with TLS if the recorded connection had TLS."""
    conn = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    if sess.get("tls"):
        ctx = ssl.create_default_context()
        ctx.check_hostname = False  # our own service on localhost, with its (test) certificate
        ctx.verify_mode = ssl.CERT_NONE
        conn = ctx.wrap_socket(conn)
    return conn


def uses_tls(sessions):
    """Does a connection start with a TLS handshake? Also after a short plaintext preamble (PostgreSQL, SMTP)."""
    return any(data.startswith(TLS_HELLO) for s in sessions for _, data, _ in s["segs"][:4])


def request_pairs(sessions):
    """For --match content: request (bytes) -> [(answer, owner)] in recorded order, over all outgoing
    connections."""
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
    """Incoming connections in the order the service answered them (not necessarily the order of accept)."""
    return sorted(inbound, key=lambda s: next((t for k, _, t in s["segs"] if k == "send"), s["start"]))


def free_port():
    """A free port: a fixed port can still be busy after a previous run (TIME_WAIT)."""
    with socket.socket() as s:
        s.bind(("0.0.0.0", 0))
        return s.getsockname()[1]


def start_service(cmd, env):
    err = tempfile.TemporaryFile()
    proc = subprocess.Popen(shlex.split(cmd), env=env, stdout=subprocess.DEVNULL, stderr=err)
    proc.err = err
    return proc


def turn_order(inbound, order):
    """Incoming connections in the order of their first turn (DtrSyncAuto, turn id 1000 + number) in the
    recording. None if not every connection has a turn; then the answering order stays (served_order).
    Needed because an answer can still overtake after the turn (the response is only flushed after the handler): in
    that order a request would wait for a turn of a request that has not been sent yet."""
    first = {}
    for pos, bid in enumerate(order):
        if bid >= 1000:
            first.setdefault(bid - 1000, pos)
    if not inbound or any(s.get("idx") not in first for s in inbound):
        return None
    return sorted(inbound, key=lambda s: first[s["idx"]])


def wait_started(procs, ports, timeout=10.0):
    """Wait until every service listens on its port, or until it has stopped. Returns the death notes of the
    services, per service in the same order as procs (None = ready)."""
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
    out = []  # per service: death note, or a message that it does not listen; None when ready
    for proc, port in zip(procs, ports):
        if death_note(proc):
            out.append(death_note(proc))
        elif any(p is proc for p, _ in waiting):
            out.append(f"service does not listen on port {port} within {timeout:.0f} s")
        else:
            out.append(None)
    return out


def death_note(proc):
    """Error output if the service has already stopped, otherwise None."""
    if proc.poll() is None:
        return None
    proc.err.seek(0)
    tail = proc.err.read().decode(errors="replace").strip().splitlines()[:3]
    return f"service stopped with code {proc.returncode}: " + " | ".join(tail)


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
        """Connection handshake (--free): may occur fewer or more times than in the recording."""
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
    """Block for one client port: counter, count, at most PER_PORT - 2 values (with more: the first ones and the last)."""
    room = PER_PORT - 2
    if len(values) > room:
        values = values[:room - 1] + values[-1:]
    return struct.pack(f"<{2 + len(values)}q", generation, len(values), *values)


PER_PORT = 34
OWNERS = 8 * (1 + 65536 * PER_PORT)  # then per local port to a dependency: for which client port

class Clock:
    """Shared wall clock for the shim, in a file that the service reads through mmap (layout: see replay_clock.c)."""

    def __init__(self, offset_ns):
        self.offset = offset_ns
        fd, self.path = tempfile.mkstemp(prefix="replay_clock_")
        os.ftruncate(fd, OWNERS + 8 * 65536)
        self.clients = {}  # client port -> "start" of the recorded incoming connection
        self.fd = fd
        self.generation = 0
        self.lock = threading.Lock()

    def owner_of(self, local_port):
        """For which recorded incoming request does the service send on this local port? None if unknown."""
        port = struct.unpack("<q", os.pread(self.fd, 8, OWNERS + 8 * local_port))[0]
        return self.clients.get(port)

    def set_tai(self, tai, port=None, reads=None):
        """Set the clock to tai; for client port port to the recorded clock reads, if there are any."""
        value = tai + self.offset
        os.pwrite(self.fd, struct.pack("<q", value), 0)
        if port is not None:
            with self.lock:
                self.generation += 1
                generation = self.generation
            os.pwrite(self.fd, clock_block(generation, reads or [value]), 8 * (1 + port * PER_PORT))


def play_outbound_order(conn, sess_no, sess, report):
    """Stub side of an outgoing connection, matched by order."""
    conn = server_side_tls(conn)  # the service may speak TLS (SSLEngine client): then the stub speaks TLS back
    for seg_no, (kind, data, _) in enumerate(sess["segs"]):
        if kind == "send":  # the service sent this to its dependency
            report.compare("out", f"verbinding {sess_no}, segment {seg_no}", data, read_exact(conn, len(data)))
        else:               # the dependency answered this
            conn.sendall(data)
    conn.close()


def owner_for(port, clock, tags):
    """Owner of a request on this outgoing port. Labels from node_tag.js first (exact per request), then the
    clock shim (which does not know who it was with an event loop), then labels without node preload."""
    if tags and tags.expect:
        owner = tags.owner_next(port)
        if owner is not None:
            return owner
    owner = clock.owner_of(port) if clock else None
    if owner is None and tags:
        owner = tags.owner_next(port)
    return owner


def server_side_tls(conn):
    """If the service starts a TLS handshake (0x16), the replay speaks TLS back with TLS_CERT/TLS_KEY."""
    conn.settimeout(10)
    if conn.recv(1, socket.MSG_PEEK) != b"":
        return conn
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(os.environ["TLS_CERT"], os.environ["TLS_KEY"])
    return ctx.wrap_socket(conn, server_side=True)


def client_side_tls(sock):
    """To a dependency with TLS (DTR_DEP_TLS=1): the test certificate is the CA; verification stays on."""
    ctx = ssl.create_default_context(cafile=os.environ["TLS_CERT"])
    return ctx.wrap_socket(sock, server_hostname="localhost")


def play_outbound_content(conn, table, used, report, clock=None, tags=None):
    """Stub side of an outgoing connection, matched by content: every request gets its recorded answer."""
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
            # the owner may wait for a label: do that outside the lock, otherwise it blocks all other stubs
            owner = owner_for(port, clock, tags) if table.get(buf) and not report.is_free(buf) else None
            with report.lock:
                hit = table.get(buf)
                if hit and report.is_free(buf):
                    reply = hit[0][0]  # do not consume and do not count
                else:
                    reply = take(hit, owner)[0] if hit else None
                    if reply is not None:
                        used[buf] += 1
            if reply is not None:
                conn.sendall(reply)
                buf = b""
            elif any(k.startswith(buf) for k in table):
                break  # request not complete yet: wait for more bytes
            else:
                report.note("out", "unknown request (not in the recording)", b"", buf[:60])
                conn.close()
                return
    conn.close()


class DateSlots:
    """Per client port the Date second of the recorded answer. A service with a Date cache (Node) reads it from
    a file that the replay maintains, so the header is exactly the recorded one (see node_tag.js)."""

    def __init__(self):
        fd, self.path = tempfile.mkstemp(prefix="replay_date_")
        os.ftruncate(fd, 8 * 65536)
        self.fd = fd

    def set(self, port, sec):
        os.pwrite(self.fd, struct.pack("<q", sec), 8 * port)


class ClockSlots:
    """Per replay client port the clock values (sec, nsec, mono) of the recorded connection. A Go service with the
    clock overlay (go_clock/) reads only its own values per connection, so the order across goroutines does
    not matter."""

    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="replay_clock_")
        self.order_path = os.path.join(self.dir, "order")

    def set(self, port, vals, idx=None):
        with open(os.path.join(self.dir, str(port)), "wb") as f:
            f.write(struct.pack("<%dq" % len(vals), *vals))
        if idx is not None:  # number of the connection, for the turn id of DtrSyncAuto (go_clock/bg)
            with open(os.path.join(self.dir, f"{port}.idx"), "w") as f:
                f.write(str(idx))

    def bg(self, bg_id, vals):
        """Clock stream of a background goroutine (bg<id>), in the recorded order of that goroutine."""
        with open(os.path.join(self.dir, f"bg{bg_id}"), "wb") as f:
            f.write(struct.pack("<%dq" % len(vals), *vals))

    def order(self, ids):
        """Recorded order of the shared steps (turn ids), see go_clock/bg/timepkg/dtr_order.go."""
        with open(self.order_path, "wb") as f:
            f.write(struct.pack("<%dq" % len(ids), *ids))


def recorded_date(sess):
    """The Date second from the recorded answer of this connection (0 if there is none)."""
    import email.utils
    import re
    for kind, data, _ in sess["segs"]:
        m = kind == "send" and re.search(rb"\r\nDate: ([^\r]+)", data, re.I)
        if m:
            return int(email.utils.parsedate_to_datetime(m.group(1).decode()).timestamp())
    return 0


def play_inbound(port, sess_no, sess, report, clock, tags=None, dates=None, clock_slots=None):
    """Client side of an incoming connection of the service."""
    conn = connect_service(port, sess, 10)
    if tags:
        tags.bind(conn.getsockname()[1], sess["start"])
    if dates:
        dates.set(conn.getsockname()[1], recorded_date(sess))
    if clock_slots is not None:
        clock_slots.set(conn.getsockname()[1], sess.get("clock", []), sess.get("idx"))
    segs = sess["segs"]
    for seg_no, (kind, data, tai) in enumerate(segs):
        if kind == "recv":  # the service received this from the client
            if clock:
                # clock at the moment the service answered back then (otherwise: the moment of receipt)
                nxt = segs[seg_no + 1][2] if seg_no + 1 < len(segs) else tai
                clock.clients[conn.getsockname()[1]] = sess["start"]
                clock.set_tai(nxt, conn.getsockname()[1], sess.get("reads", {}).get(seg_no + 1))
            conn.sendall(data)
        else:               # the service sent this back
            report.compare("in", f"verbinding {sess_no}, segment {seg_no}", data, read_exact(conn, len(data)))
    if tags:
        tags.unbind(conn.getsockname()[1], sess["start"])
    conn.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("opname")
    ap.add_argument("--pid", type=int, required=True)
    ap.add_argument("--cmd", required=True, help="command of the service; {port} and {stub} are filled in")
    ap.add_argument("--env", action="append", default=[], help="NAME=value, {stub} is filled in")
    ap.add_argument("--port", type=int, default=0, help="port the service listens on during replay (0 = free port)")
    ap.add_argument("--match", choices=["order", "content"], default="order")
    ap.add_argument("--shim", help="path to replay_clock.so to use the wall clock of the recording")
    ap.add_argument("--free", action="append", default=[],
                    help="with --match content: requests containing this text (a pool handshake) do not count")
    args = ap.parse_args()

    events = read_bin(args.opname)
    extra = {}
    sess = sessions_of(events, args.pid, extra)
    inbound = [s for s in sess if s["dir"] == "in"]
    outbound = [s for s in sess if s["dir"] == "out"]
    if not sess:
        print(f"no connections of pid {args.pid} (or its child processes) in the recording")
        return 1
    if uses_tls(sess):
        print(f"pid {args.pid}: {TLS_HINT}")
        return 1
    if any(s["tls"] for s in outbound):
        print(TLS_OUT_NOTE)
    incomplete = sum(1 for s in sess if not s["complete"])
    print(f"recording: {len(inbound)} incoming and {len(outbound)} outgoing connections of pid {args.pid}"
          + (f", {incomplete} with truncated content" if incomplete else ""))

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
            print("no clock record in the recording: clock not virtualised")

    report = Report(args.free)
    table = request_pairs(outbound) if args.match == "content" else None
    recorded_counts = {k: len(v) for k, v in table.items()} if table is not None else {}
    used = collections.Counter()

    stub = socket.socket()
    stub.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    stub.bind(("127.0.0.1", 0))
    stub.listen(4096)  # many requests at once: a small backlog makes connections wait for seconds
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
                report.note("out", "extra connection (not in the recording)", b"", b"")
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
            # one by one, in turn order if the service has shared steps, otherwise in answering order
            for i, s in enumerate(turn_order(inbound, extra.get("order", [])) or served_order(inbound)):
                play_inbound(args.port, i, s, report, clock, tags, dates, clock_slots)
        else:
            # content: incoming connections concurrent, with the same relative start times as in the recording,
            # so the service sees the same concurrency (and e.g. opens as many pool connections)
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
                report.note("out", f"request {req[:40]!r}: recorded {n} times, replayed {used[req]} times", b"", b"")

    # "identical" only if everything was really compared
    for direction, group, done in (("in", inbound, report.checked["in"]),
                                   ("out", outbound, report.checked["out"] if table is None else sum(used.values()))):
        want = sum(1 for s in group for seg in s["segs"]
                   if seg[0] == "send" and not (direction == "out" and table is not None and report.is_free(seg[1])))
        if (group or direction == "in") and (want == 0 or done < want):  # without incoming there is nothing to replay
            report.note(direction, f"not everything compared: {done} of {want} recorded messages "
                                   f"in {len(group)} connections", b"", b"")

    for direction, label in (("out", "outgoing (service -> dependencies)"), ("in", "incoming (service -> clients)")):
        d = report.diffs[direction]
        checked = report.checked[direction] if direction == "in" or table is None else sum(used.values())
        print(f"{label}: {checked} compared, {len(d)} different")
        for where, i, exp, got in d[:3]:
            print(f"  {where}" + (f", byte {i}:" if exp or got else ""))
            if exp or got:
                print(f"    recorded: {exp!r}")
                print(f"    replay: {got!r}")
    same_out = not report.diffs["out"]
    same_in = not report.diffs["in"]
    print(("OUTGOING IDENTICAL" if same_out else "OUTGOING DIFFERS") + ", "
          + ("INCOMING IDENTICAL" if same_in else "INCOMING DIFFERS"))
    return 0 if same_out else 1


if __name__ == "__main__":
    sys.exit(main())
