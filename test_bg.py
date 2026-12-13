"""Tests for the background goroutines in the replay: clock streams and recorded order from DTRCLK bg / DTRSYNC messages."""
import unittest

from replay import ClockSlots, sessions_of
from replay_cluster import SyncCoord


def ev(kind, data=b"", fd=0, tai=0, pid=200):
    return {"pid": pid, "kind": kind, "fd": fd, "tai": tai, "len": len(data), "data": data, "tid": pid}


class BgTests(unittest.TestCase):
    def events(self):
        return [
            ev("send", b"DTRCLK bg1 10 20 30", tai=1),
            ev("send", b"DTRCLK bg2 40 50 60", tai=2),
            ev("send", b"DTRSYNC b1", tai=3),
            ev("accept", fd=11, tai=4),
            ev("send", b"DTRSYNC c11", tai=5),
            ev("recv", b"GET /", fd=11, tai=6),
            ev("send", b"DTRCLK bg1 11 21 31", tai=7),
            ev("send", b"DTRSYNC b2", tai=8),
            ev("send", b"antwoord", fd=11, tai=9),
        ]

    def test_bg_clock_streams_and_order(self):
        extra = {}
        sess = sessions_of(self.events(), 200, extra)
        self.assertEqual(len(sess), 1)
        self.assertEqual(sess[0]["idx"], 0)
        self.assertEqual(dict(extra["bg"]), {1: [10, 20, 30, 11, 21, 31], 2: [40, 50, 60]})
        self.assertEqual(extra["order"], [1, 1000, 2])

    def test_without_extra_no_bg_no_crash(self):
        sess = sessions_of(self.events(), 200)
        self.assertEqual(len(sess), 1)

    def test_connection_without_segments_not_in_order(self):
        extra = {}
        events = [ev("accept", fd=12, tai=1), ev("send", b"DTRSYNC c12", tai=2)]
        sess = sessions_of(events, 200, extra)
        self.assertEqual(sess, [])
        self.assertEqual(extra["order"], [])

    def test_clockslots_writes_bg_order_and_idx(self):
        slots = ClockSlots()
        slots.bg(1, [1, 2, 3])
        slots.order([1, 1000])
        slots.set(4242, [5, 6, 7], 3)
        with open(slots.order_path, "rb") as f:
            self.assertEqual(len(f.read()), 16)
        with open(f"{slots.dir}/bg1", "rb") as f:
            self.assertEqual(len(f.read()), 24)
        with open(f"{slots.dir}/4242.idx") as f:
            self.assertEqual(f.read(), "3")


class TurnOrderTests(unittest.TestCase):
    def test_turn_order_beats_answer_order(self):
        from replay import turn_order
        a, b, c = {"idx": 0}, {"idx": 1}, {"idx": 2}
        # turns: bg 1, connection 2, bg 2, connection 0, connection 1 (the second turn of 2 does not count)
        order = [1, 1002, 2, 1000, 1001, 1002]
        self.assertEqual(turn_order([a, b, c], order), [c, a, b])

    def test_without_turn_per_connection_no_turn_order(self):
        from replay import turn_order
        self.assertIsNone(turn_order([{"idx": 0}, {"idx": 1}], [1000]))
        self.assertIsNone(turn_order([], [1000]))


class SyncCoordTests(unittest.TestCase):
    def test_order_across_services(self):
        import socket
        coord = SyncCoord([(0, 1), (1, 1), (0, 2)])
        host, port = coord.addr.split(":")
        c0 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        c1 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        for c in (c0, c1):
            c.bind(("127.0.0.1", 0))
            c.settimeout(1.0)
        dst = (host, int(port))
        c0.sendto(b"WANT 0 2", dst)  # not its turn: no GO
        c1.sendto(b"WANT 1 1", dst)
        with self.assertRaises(socket.timeout):
            c0.recvfrom(64)
        c0.sendto(b"WANT 0 1", dst)  # (0,1) is the first turn
        self.assertEqual(c0.recvfrom(64)[0], b"GO 0 1")
        c0.sendto(b"DONE 0 1", dst)
        self.assertEqual(c1.recvfrom(64)[0], b"GO 1 1")
        c1.sendto(b"DONE 1 1", dst)
        self.assertEqual(c0.recvfrom(64)[0], b"GO 0 2")
        c0.sendto(b"DONE 0 2", dst)

    def test_silent_turn_is_skipped(self):
        import socket
        coord = SyncCoord([(0, 1), (1, 1)])
        coord.SKIP_AFTER = 0.2
        host, port = coord.addr.split(":")
        c1 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        c1.bind(("127.0.0.1", 0))
        c1.settimeout(3.0)
        c1.sendto(b"WANT 1 1", (host, int(port)))  # (0,1) never comes: after SKIP_AFTER it is skipped
        self.assertEqual(c1.recvfrom(64)[0], b"GO 1 1")
        self.assertEqual(coord.skipped, 1)


if __name__ == "__main__":
    unittest.main()
