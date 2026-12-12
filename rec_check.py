"""Zet een recorder-opname (binair, zie recfile.py) om naar het dtr-trace-formaat en controleer de cross-host run.

Gebruik: python3 rec_check.py <client.bin> <server.bin>
Rollen: send op de client-host = client, recv op de server-host = server (zoals bij de bpftrace-runs).
"""
import sys

from recfile import read_bin
from xhost_check import check


def load(path, node):
    """Lees een recorder-opname en geef de send/recv-events in dtr-formaat (open/close laten we weg)."""
    events = [e for e in read_bin(path) if e["kind"] in ("send", "recv")]
    trace = []
    for i, e in enumerate(events):
        trace.append({
            "step": i + 1,
            "t": e["tai"],
            "node": node,
            "kind": e["kind"],
            "payload": {
                "pid": str(e["pid"]),
                "tid": e["tid"],
                "fd": e["fd"],
                "len": e["len"],
                "data": e["data"].decode("utf-8", "replace"),
                "truncated": len(e["data"]) < e["len"],
                "tai": e["tai"],
            },
        })
    return trace


if __name__ == "__main__":
    client = load(sys.argv[1], "client")
    server = load(sys.argv[2], "server")
    print(check(client, server))
