"""Turn a recorder recording (binary, see recfile.py) into the dtr trace format and check the cross-host run.

Usage: python3 rec_check.py <client.bin> <server.bin>
Roles: send on the client host = client, recv on the server host = server (as in the bpftrace runs).
"""
import sys

from recfile import read_bin
from xhost_check import check


def load(path, node):
    """Read a recorder recording and return the send/recv events in dtr format (we leave out open/close)."""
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
