"""Cross-host check without shared clock.

Every host has its own monotonic clock, so timestamps of two hosts cannot be compared.
We koppelen daarom op de inhoud van de stroom: de bytes die de client-host verstuurde moeten
arrive in the same order at the server host. That is a causal check that needs no clock.

Usage: python3 xhost_check.py <client bpf output> <server bpf output>
"""
import sys

from bpf_to_trace import parse


def stream(trace, kind, node):
    """Concatenated data of all events of one side, in recording order of that host."""
    return b"".join(
        e["payload"]["data"].encode("utf-8", "replace")
        for e in trace if e["node"] == node and e["kind"] == kind
    )


def causal_violations(client_trace, server_trace):
    """Per recv event: the send that sent these bytes must not be later in TAI time.

    Linked through the cumulative byte offset (stream order), so without a shared clock in the events.
    Reports the number of violations and the largest deviation in milliseconds (clock synchronisation).
    """
    sends = [e for e in client_trace if e["kind"] == "send" and "tai" in e["payload"]]
    recvs = [e for e in server_trace if e["kind"] == "recv" and "tai" in e["payload"]]
    sends.sort(key=lambda e: e["payload"]["tai"])
    recvs.sort(key=lambda e: e["payload"]["tai"])
    cum, ends = 0, []
    for e in sends:
        cum += e["payload"]["len"]
        ends.append((cum, e["payload"]["tai"]))
    violations, worst = 0, 0
    cum = 0
    for e in recvs:
        cum += e["payload"]["len"]
        # first send whose end covers the received bytes
        send_tai = next((t for end, t in ends if end >= cum), None)
        if send_tai is None:
            continue
        skew = send_tai - e["payload"]["tai"]  # > 0: ontvangen vóór verstuurd
        if skew > 0:
            violations += 1
            worst = max(worst, skew)
    return {"violations": violations, "worst_ms": round(worst / 1e6, 3)}


def check(client_trace, server_trace):
    sent_len = sum(e["payload"]["len"] for e in client_trace if e["kind"] == "send")
    recv_len = sum(e["payload"]["len"] for e in server_trace if e["kind"] == "recv")
    # data is afgekapt op 64 bytes per event; vergelijk de prefix die we echt hebben
    sent_prefix = stream(client_trace, "send", "client")
    recv_prefix = stream(server_trace, "recv", "server")
    n = min(len(sent_prefix), len(recv_prefix), 64)
    result = {
        "sent_bytes": sent_len,
        "recv_bytes": recv_len,
        "bytes_match": sent_len == recv_len,
        "prefix_match": sent_prefix[:n] == recv_prefix[:n],
    }
    result.update(causal_violations(client_trace, server_trace))
    return result


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8", errors="replace") as f:
        client = parse(f.read())
    with open(sys.argv[2], encoding="utf-8", errors="replace") as f:
        server = parse(f.read())
    # the role of every host comes from the events, so the client host has 'client' and the server host 'server'
    print(check(client, server))
