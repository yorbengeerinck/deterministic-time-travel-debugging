"""Tests for the bpftrace parser and playing real recordings."""
import json
import os
import re
import time
import unittest

from bpf_to_trace import app_pids, parse
from dtr import load, replay, trace_hash
from trace_player import build

# testdata (opnamen, uprobe-uitvoer) staat in data/
HERE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")

# Two clients (pid 100 and 101, tid 100/101), one server (pid 200, tid 200).
BPF = """Attaching 4 probes...
@gp[1, 100]: (100, 100)
@gp[2, 101]: (101, 101)
@gp[3, 200]: (200, 200)
@clk[300, 100]: (100, 5, 7)
@ev[200, 100]: (send, 100, 9, 9, bericht 0)
@ev[100, 200]: (recv, 200, 11, 9, bericht 0)
@ev[400, 100]: (send, 100, 9, 9, bericht 1)
@ev[400, 100]: (send, 100, 9, 9, bericht 1)
@ev[500, 200]: (recv, 200, 11, 18, bericht 1bericht 2)
@ev[500, 101]: (send, 101, 9, 9, c1 bericht 0)
@ev[600, 100]: (send, 100, 9, 200, xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx..)
"""


class ParseTests(unittest.TestCase):
    def test_roles(self):
        trace = parse(BPF)
        nodes = {e["payload"]["apppid"]: e["node"] for e in trace}
        self.assertEqual(nodes, {"100": "client", "101": "client", "200": "server"})

    def test_order_and_steps(self):
        trace = parse(BPF)
        self.assertEqual([e["t"] for e in trace][:5], [100, 200, 300, 400, 500])
        self.assertEqual([e["step"] for e in trace], list(range(1, len(trace) + 1)))

    def test_deduplication(self):
        trace = parse(BPF)
        self.assertEqual(sum(1 for e in trace if e["t"] == 400), 1)

    def test_no_loss_on_equal_nanosecond(self):
        # two events at t=500 in different threads both stay
        trace = parse(BPF)
        self.assertEqual(sum(1 for e in trace if e["t"] == 500), 2)

    def test_truncation_is_marked(self):
        trace = parse(BPF)
        by_t = {e["t"]: e for e in trace if e["kind"] == "send" and e["payload"]["len"] == 200}
        self.assertTrue(by_t[600]["payload"]["truncated"])
        self.assertFalse(trace[1]["payload"]["truncated"])

    def test_payload(self):
        trace = parse(BPF)
        self.assertEqual(trace[0]["payload"], {"pid": "200", "apppid": "200", "tid": 200, "fd": 11,
                                               "len": 9, "data": "bericht 0", "truncated": False})

    def test_bpf_pid_converted_to_app_pid(self):
        shifted = BPF.replace("@gp[1, 100]: (100, 100)", "@gp[1, 5100]: (5100, 100)")
        shifted = shifted.replace("@clk[300, 100]: (100, 5, 7)", "@clk[300, 100]: (5100, 5, 7)")
        shifted = shifted.replace("@ev[200, 100]: (send, 100,", "@ev[200, 100]: (send, 5100,")
        shifted = shifted.replace("@ev[400, 100]: (send, 100,", "@ev[400, 100]: (send, 5100,")
        shifted = shifted.replace("@ev[600, 100]: (send, 100,", "@ev[600, 100]: (send, 5100,")
        trace = parse(shifted)
        self.assertEqual(sorted({e["payload"]["apppid"] for e in trace if e["node"] == "client"}), ["100", "101"])

    def test_pid_without_gp_link_errors(self):
        with self.assertRaises(ValueError):
            parse("@ev[9, 9]: (send, 777, 4, 1, a)")

    def test_malformed_line_errors(self):
        with self.assertRaises(ValueError):
            parse("@ev[1, 2]: (send, 3")

    def test_app_pids(self):
        self.assertEqual(app_pids("PIDS server=7 clients=8,9\n"), {"server": "7", "clients": {"8", "9"}})
        self.assertIsNone(app_pids("geen regel"))


class PlayerTests(unittest.TestCase):
    def test_replay_gives_identical_trace(self):
        trace = parse(BPF)
        rec = json.loads(json.dumps({"trace": trace}))
        replay(build(trace), rec)  # raises DivergenceError on deviation

    def test_goto_and_back(self):
        trace = parse(BPF)
        sim = build(trace)
        sim.run()
        sim.goto(1)  # first event: recv on the server
        self.assertEqual((sim.states["server"]["bytes"], sim.states["client"]["bytes"]), (9, 0))
        sim.goto(2)  # second event: send of the client
        self.assertEqual(sim.states["client"]["bytes"], 9)
        sim.back()
        self.assertEqual((sim.step, sim.states["client"]["bytes"]), (1, 0))


def scenario_pids(app_file):
    """Server and client pids of one scenario, from the app log (PIDS lines of Python or C)."""
    path = os.path.join(HERE, app_file)
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        text = f.read()
    server = re.search(r"PIDS server=(\d+)", text)
    py = re.search(r"PIDS server=(\d+) clients=([\d,]+)", text)
    c = re.search(r"PIDS client=(\d+)", text)
    if py:
        return {"server": py.group(1), "clients": set(py.group(2).split(","))}
    if server and c:
        return {"server": server.group(1), "clients": {c.group(1)}}
    return None


class EchteOpnameTests(unittest.TestCase):
    """Only run if the real run has happened."""

    def setUp(self):
        path = os.path.join(HERE, "opname_echt.json")
        if not os.path.exists(path):
            self.skipTest("no opname_echt.json yet (run run_uprobe_poc.sh and bpf_to_trace.py)")
        self.rec = load(path)
        self.trace = self.rec["trace"]

    def test_hash_matches(self):
        self.assertEqual(trace_hash(self.trace), self.rec["hash"])

    def test_all_sent_bytes_received(self):
        sent = sum(e["payload"]["len"] for e in self.trace if e["kind"] == "send")
        got = sum(e["payload"]["len"] for e in self.trace if e["kind"] == "recv" and e["node"] == "server")
        self.assertGreater(sent, 0)
        self.assertEqual(got, sent)

    def test_pids_match_app_exactly(self):
        # pids are converted through @gp to the pids the app reports itself; filtered per scenario
        app = scenario_pids("uprobe_app.txt")
        self.assertIsNotNone(app, "no PIDS line in uprobe_app.txt")
        traced_clients = {e["payload"]["apppid"] for e in self.trace
                          if e["node"] == "client" and e["payload"]["apppid"] in app["clients"] | {app["server"]}}
        traced_server = {e["payload"]["apppid"] for e in self.trace
                         if e["node"] == "server" and e["payload"]["apppid"] in app["clients"] | {app["server"]}}
        self.assertEqual(traced_clients, app["clients"])
        self.assertEqual(traced_server, {app["server"]})

    def test_c_server_and_client_pids(self):
        # the C service logs its own pids; the trace must contain exactly those
        path = os.path.join(HERE, "uprobe_app_c.txt")
        if not os.path.exists(path):
            self.skipTest("no uprobe_app_c.txt yet (C scenario not run)")
        with open(path, encoding="utf-8") as f:
            text = f.read()
        server = re.search(r"PIDS server=(\d+)", text).group(1)
        client = re.search(r"PIDS client=(\d+)", text).group(1)
        c_events = [e for e in self.trace if e["payload"]["apppid"] in {server, client}]
        self.assertEqual({e["payload"]["apppid"] for e in c_events if e["node"] == "server"}, {server})
        self.assertEqual({e["payload"]["apppid"] for e in c_events if e["node"] == "client"}, {client})

    def test_c_threads_have_own_tids(self):
        path = os.path.join(HERE, "uprobe_app_c.txt")
        if not os.path.exists(path):
            self.skipTest("no uprobe_app_c.txt yet (C scenario not run)")
        with open(path, encoding="utf-8") as f:
            client = re.search(r"PIDS client=(\d+) threads=(\d+)", f.read())
        pid, threads = client.group(1), int(client.group(2))
        tids = {e["payload"]["tid"] for e in self.trace
                if e["payload"]["apppid"] == pid and e["kind"] == "send"}
        self.assertEqual(len(tids), threads)

    def test_all_bytes_per_scenario_received(self):
        # per service: the sum of what the clients of this service sent must equal what the server read
        for app_file in ("uprobe_app.txt", "uprobe_app_c.txt"):
            app = scenario_pids(app_file)
            if app is None:
                continue
            sent = sum(e["payload"]["len"] for e in self.trace
                       if e["kind"] == "send" and e["payload"]["apppid"] in app["clients"])
            got = sum(e["payload"]["len"] for e in self.trace
                      if e["kind"] == "recv" and e["payload"]["apppid"] == app["server"])
            with self.subTest(app_file=app_file):
                self.assertGreater(sent, 0)
                self.assertEqual(got, sent)

    def test_long_messages_marked_truncated(self):
        long_sends = [e for e in self.trace if e["kind"] == "send" and e["payload"]["len"] == 200]
        self.assertGreater(len(long_sends), 0)
        self.assertTrue(all(e["payload"]["truncated"] for e in long_sends))

    def test_replay_of_real_recording(self):
        replay(build(self.trace), self.rec)


class ContainerTests(unittest.TestCase):
    """Two containers (own pid namespace, both app pid 1), logged by run_container_poc.sh."""

    def setUp(self):
        path = os.path.join(HERE, "opname_container.json")
        if not os.path.exists(path):
            self.skipTest("no opname_container.json yet (run run_container_poc.sh)")
        self.trace = load(path)["trace"]

    def test_containers_have_own_host_pids(self):
        client_pids = {e["payload"]["pid"] for e in self.trace if e["node"] == "client"}
        server_pids = {e["payload"]["pid"] for e in self.trace if e["node"] == "server"}
        self.assertEqual(len(client_pids), 1)
        self.assertEqual(len(server_pids), 1)
        self.assertNotEqual(client_pids, server_pids)

    def test_app_pid_is_1_inside_container(self):
        # both containers have pid 1 in their own namespace: the parser must not let that collide
        apppids = {e["payload"]["apppid"] for e in self.trace}
        self.assertEqual(apppids, {"1"})

    def test_sent_bytes_received(self):
        # DNS queries (fd to the resolver, binary content, 21 bytes) do not belong to the app: count apart
        app_sends = [e for e in self.trace if e["kind"] == "send" and e["payload"]["data"][:1] in ("t", "x")]
        dns_sends = [e for e in self.trace if e["kind"] == "send" and e not in app_sends]
        sent = sum(e["payload"]["len"] for e in app_sends)
        got = sum(e["payload"]["len"] for e in self.trace if e["kind"] == "recv" and e["node"] == "server")
        self.assertGreater(sent, 0)
        self.assertEqual(got, sent)
        self.assertTrue(all(e["payload"]["len"] == 21 for e in dns_sends))  # the DNS queries themselves

    def test_no_events_lost_at_scale(self):
        # the client reports itself: N threads x (M messages + 1 long message). The trace must have exactly that many
        # app sends. A full bpftrace map lets events drop silently; this catches that.
        path = os.path.join(HERE, "uprobe_app_cli.txt")
        if not os.path.exists(path):
            self.skipTest("no uprobe_app_cli.txt yet")
        with open(path, encoding="utf-8") as f:
            m = re.search(r"(?:klaar|done): (\d+) threads, (\d+) (?:berichten elk|messages each)", f.read())
        self.assertIsNotNone(m, "no completion line in the client log")
        threads, msgs = int(m.group(1)), int(m.group(2))
        app_sends = [e for e in self.trace if e["kind"] == "send" and e["payload"]["data"][:1] in ("t", "x")]
        self.assertEqual(len(app_sends), threads * (msgs + 1))

    def test_replay(self):
        replay(build(self.trace), {"trace": self.trace})


class PerlTests(unittest.TestCase):
    """Perl service in two containers (second language), logged by run_perl_poc.sh."""

    def setUp(self):
        path = os.path.join(HERE, "opname_perl.json")
        if not os.path.exists(path):
            self.skipTest("no opname_perl.json yet (run run_perl_poc.sh and bpf_to_trace.py)")
        self.trace = load(path)["trace"]
        self.msgs = None
        cli = os.path.join(HERE, "uprobe_app_perl_cli.txt")
        if os.path.exists(cli):
            with open(cli, encoding="utf-8") as f:
                m = re.search(r"(?:klaar|done): 1 client, (\d+) (?:berichten|messages)", f.read())
            self.msgs = int(m.group(1)) if m else None

    def test_two_containers_own_host_pids(self):
        client = {e["payload"]["pid"] for e in self.trace if e["node"] == "client"}
        server = {e["payload"]["pid"] for e in self.trace if e["node"] == "server"}
        self.assertEqual((len(client), len(server)), (1, 1))
        self.assertNotEqual(client, server)

    def test_sent_bytes_received(self):
        # perl messages start with 'p', the long message with 'x'; DNS queries count apart
        app_sends = [e for e in self.trace if e["kind"] == "send" and e["payload"]["data"][:1] in ("p", "x")]
        sent = sum(e["payload"]["len"] for e in app_sends)
        got = sum(e["payload"]["len"] for e in self.trace if e["kind"] == "recv" and e["node"] == "server")
        self.assertGreater(sent, 0)
        self.assertEqual(got, sent)

    def test_app_send_count_matches(self):
        if self.msgs is None:
            self.skipTest("no uprobe_app_perl_cli.txt yet")
        app_sends = [e for e in self.trace if e["kind"] == "send" and e["payload"]["data"][:1] in ("p", "x")]
        self.assertEqual(len(app_sends), self.msgs + 1)

    def test_replay(self):
        replay(build(self.trace), {"trace": self.trace})


class MultiTaalTests(unittest.TestCase):
    """Eight languages in one syscall trace (trace_sys.bt, run_multi_poc.sh). Every client sends 3 messages
    with ' bericht ' in the text; the server receives all app bytes."""

    def setUp(self):
        path = os.path.join(HERE, "opname_multi.json")
        if not os.path.exists(path):
            self.skipTest("no opname_multi.json yet (run run_multi_poc.sh and bpf_to_trace.py)")
        self.trace = load(path)["trace"]

    def _app_send(self, e):
        d = e["payload"]["data"]
        return e["kind"] == "send" and (" bericht " in d or d[:1] == "x")

    def test_every_client_sends_its_messages(self):
        clients = {e["payload"]["pid"] for e in self.trace if e["node"] == "client"}
        self.assertEqual(len(clients), 8)
        for pid in clients:
            with self.subTest(client=pid):
                n = sum(1 for e in self.trace if e["node"] == "client" and e["payload"]["pid"] == pid
                        and e["kind"] == "send" and " bericht " in e["payload"]["data"])
                self.assertEqual(n, 3)

    def test_server_receives_all_app_bytes(self):
        app_sent = sum(e["payload"]["len"] for e in self.trace if e["node"] == "client" and self._app_send(e))
        got = sum(e["payload"]["len"] for e in self.trace if e["node"] == "server" and e["kind"] == "recv")
        self.assertGreater(app_sent, 0)
        self.assertEqual(got, app_sent)

    def test_replay(self):
        replay(build(self.trace), {"trace": self.trace})


class CrossHostTests(unittest.TestCase):
    """Two VMware hosts (test = 172.16.120.164 as client, test2 = 172.16.120.163 as server).
    No shared clock: we match on bytes, not on time (see xhost_check.py)."""

    def setUp(self):
        if not (os.path.exists(os.path.join(HERE, "xhost_trace_164.txt"))
                and os.path.exists(os.path.join(HERE, "xhost_trace_163.txt"))):
            self.skipTest("no cross-host traces yet")
        from xhost_check import check
        with open(os.path.join(HERE, "xhost_trace_164.txt"), encoding="utf-8", errors="replace") as f:
            client = parse(f.read())
        with open(os.path.join(HERE, "xhost_trace_163.txt"), encoding="utf-8", errors="replace") as f:
            server = parse(f.read())
        self.result = check(client, server)

    def test_all_bytes_arrive(self):
        self.assertGreater(self.result["sent_bytes"], 0)
        self.assertTrue(self.result["bytes_match"])

    def test_content_matches(self):
        self.assertTrue(self.result["prefix_match"])

    def test_all_languages_cross_host(self):
        # per language: client on test (164), server on test2 (163); bytes and content must be right
        from xhost_check import check
        for lang in ("python", "perl", "node", "ruby", "php", "java", "go", "c"):
            with self.subTest(taal=lang):
                files = [os.path.join(HERE, f"xhost_{lang}_164.txt"), os.path.join(HERE, f"xhost_{lang}_163.txt")]
                if not all(os.path.exists(f) for f in files):
                    self.skipTest(f"no cross-host trace for {lang}")
                with open(files[0], encoding="utf-8", errors="replace") as f:
                    client = parse(f.read())
                with open(files[1], encoding="utf-8", errors="replace") as f:
                    server = parse(f.read())
                r = check(client, server)
                self.assertTrue(r["bytes_match"], r)
                self.assertTrue(r["prefix_match"], r)
                # causal order on TAI time (NTP synchronised): no recv before the matching send
                self.assertEqual(r["violations"], 0, r)


class RecorderBinTests(unittest.TestCase):
    """Read binary recorder records (40 byte header + content of variable length)."""

    def test_records_of_different_length(self):
        import tempfile
        from recfile import pack, read_bin
        raw = pack(2, 4242, 4243, 5, 2, 3, b"abc") + pack(1, 4242, 4243, 5, 1, 9, b"bericht 0") + pack(3, 4242, 4243, 5, 5, 0)
        fd, path = tempfile.mkstemp(suffix=".bin")
        os.close(fd)
        try:
            with open(path, "wb") as f:
                f.write(raw)
            evs = read_bin(path)
        finally:
            os.remove(path)
        self.assertEqual([e["kind"] for e in evs], ["send", "recv", "close"])  # sorted by time
        self.assertEqual(evs[0]["data"], b"bericht 0")
        self.assertEqual(evs[1]["data"], b"abc")
        self.assertEqual(evs[2]["data"], b"")


class ReplayTests(unittest.TestCase):
    """Protocol-independent replay: splitting a recording into connections and segments."""

    def test_connections_and_merged_segments(self):
        from replay import sessions_of
        ev = lambda t, k, fd, data=b"", length=None: {"tai": t, "pid": 7, "fd": fd, "kind": k, "data": data,
                                                      "len": len(data) if length is None else length}
        events = [
            ev(1, "accept", 4), ev(2, "recv", 4, b"GET / "), ev(3, "recv", 4, b"HTTP/1.0"),
            ev(4, "socket", 5), ev(5, "send", 5, b"GET stock"), ev(6, "recv", 5, b"9"),
            ev(7, "send", 4, b"ok"), ev(8, "close", 4),
            ev(9, "accept", 4), ev(10, "recv", 4, b"xx", length=5000), ev(11, "close", 4),  # fd reused, truncated
        ]
        sess = sessions_of(events, 7)
        self.assertEqual([s["dir"] for s in sess], ["in", "out", "in"])
        self.assertEqual(sess[0]["segs"], [("recv", b"GET / HTTP/1.0", 2), ("send", b"ok", 7)])  # tai = first piece
        self.assertEqual(sess[1]["segs"], [("send", b"GET stock", 5), ("recv", b"9", 6)])
        self.assertFalse(sess[2]["complete"])

    def test_requests_matched_by_content(self):
        from replay import request_pairs
        # two pool connections, interleaved in time: answers per request in recorded order
        sessions = [{"segs": [("send", b"GET x", 1), ("recv", b"1", 2), ("send", b"GET x", 5), ("recv", b"3", 6)]},
                    {"segs": [("send", b"GET x", 3), ("recv", b"2", 4), ("send", b"PING", 7)]}]
        table = request_pairs(sessions)
        self.assertEqual([r for r, _ in table[b"GET x"]], [b"1", b"2", b"3"])
        self.assertEqual([r for r, _ in table[b"PING"]], [b""])

    def test_empty_result_never_identical(self):
        from replay_cluster import answers_match
        self.assertFalse(answers_match([], [], False))  # recording without answers (missed writev)
        self.assertFalse(answers_match([], [b"H\r\n\r\nok"], False))
        self.assertTrue(answers_match([b"Date: 2\r\n\r\nok"], [b"Date: 1\r\n\r\nok"], False))
        self.assertFalse(answers_match([b"Date: 2\r\n\r\nok"], [b"Date: 1\r\n\r\nok"], True))

    def test_pick_recording_per_host(self):
        from replay_cluster import pick_recording
        a, b = [{"pid": 1}], [{"pid": 2}]
        self.assertIs(pick_recording([a, b], 2), b)
        self.assertRaises(ValueError, pick_recording, [a, b], 3)  # nowhere
        self.assertRaises(ValueError, pick_recording, [a, a], 1)  # ambiguous

    def test_order_on_dependency_clock(self):
        from replay_cluster import with_dep_times
        service = [{"segs": [("send", b"GET", 100), ("recv", b"9", 110)]}]  # clock of the service runs ahead
        dep = [{"segs": [("recv", b"GET", 500), ("send", b"9", 501)]},      # same conversation, much later
               {"segs": [("recv", b"GET", 97), ("send", b"9", 98)]},
               {"segs": [("recv", b"GET", 99), ("send", b"8", 99)]}]        # other answer: not this one
        out = with_dep_times(service, dep)
        self.assertEqual(out[0]["segs"], [("send", b"GET", 97), ("recv", b"9", 110)])
        self.assertEqual(len(dep), 2)
        self.assertRaises(ValueError, with_dep_times, [{"segs": [("send", b"SET", 1)]}], dep)

    def test_incoming_in_answering_order(self):
        from replay import served_order
        a = {"start": 1, "segs": [("recv", b"a", 2), ("send", b"A", 9)]}  # accepted first, answered last
        b = {"start": 3, "segs": [("recv", b"b", 4), ("send", b"B", 5)]}
        self.assertEqual(served_order([a, b]), [b, a])

    def test_stopped_service_is_reported(self):
        import sys
        from replay import death_note, start_service
        exe = sys.executable.replace(chr(92), "/")
        p = start_service(f'"{exe}" -c "import sys; sys.exit(str(6*7))"', None)
        p.wait()
        self.assertIn("42", death_note(p))

    def test_free_handshake(self):
        from replay import Report
        r = Report(["SETINFO"])
        self.assertTrue(r.is_free(b"*4 CLIENT SETINFO x"))
        self.assertFalse(r.is_free(b"GET stock"))

    def test_identical_requests_go_to_owner(self):
        from replay import sessions_of
        from replay_cluster import Claims
        ev = lambda tai, tid, kind, fd, data=b"": {"tai": tai, "pid": 1, "tid": tid, "kind": kind, "fd": fd,
                                                   "data": data, "len": len(data)}
        events = [ev(1, 1, "accept", 3), ev(2, 1, "accept", 4), ev(3, 1, "socket", 5), ev(4, 1, "socket", 6),
                  ev(10, 11, "recv", 3, b"a"), ev(11, 12, "recv", 4, b"b"),
                  ev(12, 12, "send", 6, b"GET"), ev(13, 11, "send", 5, b"GET"),  # thread 12 was first
                  ev(20, 11, "send", 3, b"ra"), ev(21, 12, "send", 4, b"rb")]
        sess = sessions_of(events, 1)
        a, b = (s["start"] for s in sess if s["dir"] == "in")
        self.assertEqual([s["owner"] for s in sess if s["dir"] == "out"], [{0: a}, {0: b}])
        loop = [dict(e, tid=1) for e in events]  # one thread serving both interleaved: no owner
        self.assertEqual([s["owner"] for s in sessions_of(loop, 1) if s["dir"] == "out"], [{}, {}])
        c = Claims([(b"GET", b"10", b), (b"GET", b"9", a), (b"GET", b"8", None)])
        self.assertEqual(c.claim(b"GET", lambda: a), (1, b"9"))
        self.assertEqual(c.claim(b"GET", lambda: 12345), (0, b"10"))  # unknown owner: the oldest
        self.assertEqual(c.claim(b"GET"), (2, b"8"))

    def test_requests_claimed_by_content(self):
        from replay_cluster import Claims
        c = Claims([(b"GET x", b"1"), (b"SET x", b"+OK"), (b"GET x", b"2")])
        self.assertIs(c.claim(b"GET"), True)      # not complete yet
        self.assertEqual(c.claim(b"GET x"), (0, b"1"))
        self.assertEqual(c.claim(b"GET x"), (2, b"2"))
        self.assertIsNone(c.claim(b"GET x"))      # used up
        self.assertIsNone(c.claim(b"DEL x"))      # never recorded
        c = Claims([], free=[(b"HELLO", b"+OK")])
        self.assertEqual(c.claim(b"HELLO"), (None, b"+OK"))
        self.assertEqual(c.claim(b"HELLO"), (None, b"+OK"))  # does not run out

    def test_sessions_follow_child_processes(self):
        from replay import sessions_of
        ev = lambda tai, pid, kind, fd, data=b"", n=None: {"tai": tai, "pid": pid, "kind": kind, "fd": fd,
                                                           "data": data, "len": len(data) if n is None else n}
        events = [
            ev(1, 10, "accept", 4),
            ev(2, 11, "fork", -1, n=10),     # child inherits fd 4
            ev(3, 10, "close", 4),           # parent closes its copy
            ev(4, 11, "recv", 4, b"vraag"),
            ev(5, 12, "fork", -1, n=11),     # grandchild
            ev(6, 12, "socket", 5),
            ev(7, 12, "send", 5, b"naar redis"),
            ev(8, 11, "send", 4, b"antwoord"),
            ev(9, 99, "socket", 4),          # foreign process
            ev(10, 99, "send", 4, b"niet van ons"),
            ev(11, 12, "fork", -1, n=99),    # pid 12 reused by a foreign process
            ev(12, 12, "socket", 6),
            ev(13, 12, "send", 6, b"ook niet"),
        ]
        got = [(s["dir"], [(k, d) for k, d, _ in s["segs"]]) for s in sessions_of(events, 10)]
        self.assertEqual(got, [("in", [("recv", b"vraag"), ("send", b"antwoord")]),
                               ("out", [("send", b"naar redis")])])

    def test_clock_reads_belong_to_answer(self):
        import struct
        import tempfile
        from recfile import read_bin, pack, HDR
        from replay import clock_block, sessions_of, PER_PORT
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "o.bin")
            with open(path, "wb") as f:  # tai, pid, tid, fd, kind, length
                f.write(pack(10, 7, 71, 3, 3, 0) + pack(20, 7, 71, 3, 2, 5, b"vraag")
                        + pack(50, 7, 71, 3, 1, 8, b"antwoord"))
            reads = [pack(15, 7, 71, -1, 9, 111), pack(30, 7, 71, -1, 9, 222), pack(35, 7, 99, -1, 9, 333),
                     bytes(HDR.size), pack(40, 7, 71, -1, 9, 444), pack(60, 7, 71, -1, 9, 555)]
            with open(path + ".clock", "wb") as f:  # counter, records (an empty slot does not count), unused space
                f.write(struct.pack("<q", len(reads)) + b"".join(reads) + bytes(400))
            (s,) = sessions_of(read_bin(path), 7)
        self.assertEqual(s["reads"], {1: [222, 444]})  # not: before the request, other thread, after the answer
        # an event loop: the same thread reads two requests interleaved, then the reads cannot be assigned
        ev = lambda tai, kind, fd, n=1: {"tai": tai, "pid": 1, "tid": 1, "kind": kind, "fd": fd, "data": b"x" * n, "len": n}
        loop = [ev(1, "accept", 3), ev(2, "accept", 4), ev(3, "recv", 3), ev(4, "recv", 4), ev(5, "time", -1, 5),
                ev(6, "send", 3), ev(7, "time", -1, 7), ev(8, "send", 4)]
        self.assertEqual([s["reads"] for s in sessions_of(loop, 1)], [{}, {}])
        block = struct.unpack(f"<{PER_PORT}q", clock_block(3, list(range(100))))
        self.assertEqual((block[:2], block[-2:]), ((3, PER_PORT - 2), (30, 99)))

    def test_full_clock_file_is_reported(self):
        import contextlib
        import io
        import struct
        import tempfile
        from recfile import clock_records, pack, HDR
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "c")
            with open(path, "wb") as f:  # 5 reads counted, room for 2
                f.write(struct.pack("<q", 5) + pack(1, 1, 1, -1, 9, 7) * 2)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(len(clock_records(path)), 2 * HDR.size)
        self.assertIn("3 clock reads", err.getvalue())

    def test_decrypted_connection(self):
        from replay import sessions_of
        ev = lambda tai, kind, data=b"": {"tai": tai, "pid": 7, "kind": kind, "fd": 3, "data": data, "len": len(data)}
        events = [ev(1, "socket"), ev(2, "send", b"SSLRequest"), ev(3, "recv", b"S"), ev(4, "tls"),
                  ev(5, "send", b"vraag"), ev(6, "recv", b"antwoord")]
        (s,) = sessions_of(events, 7)
        self.assertTrue(s["tls"])
        self.assertEqual([(k, d) for k, d, _ in s["segs"]], [("send", b"vraag"), ("recv", b"antwoord")])

    def test_node_label_links_outgoing_to_incoming(self):
        from replay import sessions_of
        ev = lambda tai, tid, kind, fd, data=b"": {"tai": tai, "pid": 1, "tid": tid, "kind": kind, "fd": fd,
                                                   "data": data, "len": len(data)}
        events = [ev(1, 1, "accept", 3), ev(2, 1, "socket", 4), ev(3, 1, "socket", 5),
                  ev(4, 1, "recv", 3, b"GET"),
                  ev(5, 1, "send", 5, b"DTRTAG 4 50000 3 61000\n"),  # label: do not count as traffic
                  ev(6, 1, "send", 4, b"*2 stock"), ev(7, 1, "recv", 4, b"$2 10"), ev(8, 1, "send", 3, b"ok")]
        sess = sessions_of(events, 1)
        inbound = next(s for s in sess if s["dir"] == "in")
        (outbound,) = [s for s in sess if s["dir"] == "out"]  # the label socket stays out of view
        self.assertEqual(outbound["owner"], {0: inbound["start"]})

    def test_tags_gives_owner_per_outgoing_port(self):
        import socket as sk
        from replay import Tags
        tags = Tags()
        tags.expect = True
        tags.bind(61000, "verzoek-a")
        tags.bind(61001, "verzoek-b")
        u = sk.socket(sk.AF_INET, sk.SOCK_DGRAM)
        host, port = tags.addr.split(":")
        u.sendto(b"DTRTAG 4 50000 3 61001\n", (host, int(port)))
        time.sleep(0.2)  # the label arrives over UDP in its own thread; without waiting the test was a race
        self.assertEqual(tags.owner_next(50000), "verzoek-b")
        self.assertIsNone(tags.owner_next(59999))

    def test_tls_is_recognised(self):
        from replay import uses_tls
        hello = bytes([0x16, 3, 1, 0, 5]) + b"hallo"
        conn = lambda *data: {"segs": [("send", d, 0) for d in data]}
        self.assertTrue(uses_tls([conn(hello)]))
        self.assertTrue(uses_tls([conn(b"SSLRequest", b"S", hello)]))  # PostgreSQL
        self.assertFalse(uses_tls([conn(b"GET / HTTP/1.1", b"*2")]))

    def test_mask_ignores_only_random_bytes(self):
        import re
        from replay_cluster import masked
        m = [re.compile(b'KEY=.{4}', re.S)]
        a, b = b'R KEY=AAAA Z', b'R KEY=B' + bytes([0, 10]) + b'B Z'
        self.assertEqual(masked(a, m), masked(b, m))
        self.assertNotEqual(masked(a, m), masked(b.replace(b'Z', b'Y'), m))

    def test_sequencer_only_lets_next_through(self):
        from replay_cluster import Sequencer
        seq = Sequencer([(1, 0), (2, 0), (1, 1)])
        self.assertTrue(seq.wait_turn(1, 0, timeout=0.01))
        seq.advance(1, 0)
        self.assertTrue(seq.wait_turn(2, 0, timeout=0.01))
        seq.advance(2, 0)
        self.assertEqual(seq.pos, 2)
        # (1, 1) does not come in time for the order: once there is no progress any more, it is not waited for
        seq2 = Sequencer([(1, 0), (2, 0), (1, 1)])
        t = time.monotonic()
        self.assertTrue(seq2.wait_turn(1, 1, timeout=0.05))
        self.assertLess(time.monotonic() - t, 1)
        self.assertEqual((seq2.pos, seq2.skipped), (2, 2))
        # a request that still arrives after being skipped goes through at once and does not change the order
        self.assertTrue(seq2.wait_turn(1, 0, timeout=0.01))
        seq2.advance(1, 0)
        self.assertEqual((seq2.pos, seq2.late, seq2.done[1]), (2, 1, 1))

    def test_release_does_not_stall_on_reordered_requests(self):
        import bisect
        from replay_cluster import release_points
        # release order: first the request sent at time 30, then the one of time 10
        points = release_points([30, 10, 50])
        self.assertEqual(bisect.bisect_left(points, 20), 0)  # do not wait for something after a later sent request
        self.assertEqual(bisect.bisect_left(points, 40), 2)

    def test_recording_of_the_race(self):
        path = os.path.join(HERE, "race2.bin")
        if not os.path.exists(path):
            self.skipTest("no race2.bin")
        from recfile import read_bin
        from replay import sessions_of
        events = read_bin(path)
        services = sorted({e["pid"] for e in events if e["kind"] == "send" and b"SET" in e["data"]})
        self.assertEqual(len(services), 2)  # A en B
        for pid in services:
            sess = sessions_of(events, pid)
            self.assertEqual(sum(1 for s in sess if s["dir"] == "out"), 1)  # one Redis connection per service
            self.assertTrue(all(s["complete"] for s in sess))


if __name__ == "__main__":
    unittest.main()
