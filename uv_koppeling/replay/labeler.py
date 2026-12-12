"""Labeler: zet de libuv-tap (uvtap) om in replay-labels, zonder iets in de service te wijzigen.

Leest de regels van uvtap (zie analyze.py voor de soorten) in volgorde en kent per uitgaande RESP-schrijf een klant toe,
met dezelfde regels als analyze.py (sync, verbinding, fifo). Het label is (uitgaande lokale poort, klant-poort): precies
wat Tags in replay.py verwacht. Poorten worden opgezocht via /proc op het moment van de gebeurtenis.

Verschil met analyze.py: hier is geen orakel, en er wordt meteen gelabeld. Een schrijf zonder eigenaar krijgt label None,
zodat de wachtrij per uitgaande poort gelijk blijft met de schrijfvolgorde.
"""
import collections
import os
import threading


def port_of(pid, fd, remote):
    """Lokale (of externe) TCP-poort van fd van proces pid, of None."""
    try:
        inode = os.readlink(f"/proc/{pid}/fd/{fd}").split("[")[1].rstrip("]")
    except (OSError, IndexError):
        return None
    for table in ("tcp", "tcp6"):
        try:
            with open(f"/proc/{pid}/net/{table}") as f:
                next(f)
                for line in f:
                    cols = line.split()
                    if cols[9] == inode:
                        addr = cols[2] if remote else cols[1]
                        return int(addr.rsplit(":", 1)[1], 16)
        except OSError:
            continue
    return None


class Proc:
    """Staat per proces (pid): klanten, uitgaande verbindingen, fifo-wachtrij."""

    def __init__(self):
        self.clients = {}      # stream -> fd (geaccepteerd)
        self.deps = set()      # uitgaande streams (connect)
        self.conn_owner = {}   # uitgaande stream -> klant-fd die bezig was bij aanmaken
        self.pending = []      # (stream, fd) klantlezingen zonder antwoord, oudste eerst
        self.done = set()
        self.learned = {}


class Labeler:
    def __init__(self, targets):
        """targets: dict live-pid -> Tags-object van die service. Wordt door de replay gevuld."""
        self.targets = targets
        self.procs = collections.defaultdict(Proc)
        self.lock = threading.RLock()  # feed houdt het slot en roept _label aan, die het ook pakt
        self.stats = collections.Counter()

    def feed(self, line):
        p = line.split()
        if len(p) < 10 or p[0] not in ("R", "W", "C", "K"):
            return
        pid, kind, s, fd = int(p[2]), int(p[4]), p[5], int(p[6])
        cur, curfd = p[7], int(p[8])
        hexdata = p[10] if len(p) > 10 else ""
        st = self.procs[pid]
        with self.lock:
            if kind == 4:
                st.clients.pop(s, None); st.deps.discard(s); st.conn_owner.pop(s, None)
                st.learned.pop(s, None); st.done.discard(s)
                st.pending[:] = [x for x in st.pending if x[0] != s]
            elif kind == 6:
                st.clients[s] = fd
            elif kind == 5:
                st.deps.add(s)
                st.conn_owner[s] = curfd if cur != "0" and cur in st.clients else None
            elif kind == 1:
                if s in st.clients:
                    if fd >= 0:
                        st.clients[s] = fd
                    if s not in st.done and all(x[0] != s for x in st.pending):
                        st.pending.append((s, st.clients[s]))
            elif kind in (2, 3):
                if hexdata.startswith("485454") and s in st.clients:  # antwoord naar klant
                    st.done.add(s)
                    st.pending[:] = [x for x in st.pending if x[0] != s]
                elif hexdata.startswith("2a") and s not in st.clients:  # uitgaande RESP-schrijf
                    self._label(pid, st, s, fd, cur, curfd)

    def _label(self, pid, st, s, fd, cur, curfd):
        tags = self.targets.get(pid)
        if tags is None:
            return
        sync = cur != "0" and cur in st.clients
        if sync:
            owner, how = curfd, "sync"
            st.learned[s] = curfd
        elif st.conn_owner.get(s) is not None:
            owner, how = st.conn_owner[s], "verbinding"
        elif st.pending and os.environ.get("LABEL_FIFO") == "1":
            owner, how = st.pending[0][1], "fifo"  # gok: alleen aan als expliciet gevraagd
        else:
            owner, how = None, "onzeker"
        self.stats[how] += 1
        out_port = port_of(pid, fd, remote=False)
        client_port = port_of(pid, owner, remote=True) if owner is not None and owner >= 0 else None
        if out_port is None:
            self.stats["uitgaande poort onbekend"] += 1
            return
        if client_port is None:
            self.stats["klantpoort onbekend"] += 1
        with self.lock:
            tags.out.setdefault(out_port, collections.deque()).append(client_port)
