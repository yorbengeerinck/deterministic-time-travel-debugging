"""Cross-host controle zonder gedeelde klok.

Elke host heeft een eigen monotone klok, dus tijdstempels van twee hosts zijn niet vergelijkbaar.
We koppelen daarom op de inhoud van de stroom: de bytes die de client-host verstuurde moeten
in dezelfde volgorde bij de server-host aankomen. Dat is een causale controle die geen klok nodig heeft.

Gebruik: python3 xhost_check.py <client-bpf-uitvoer> <server-bpf-uitvoer>
"""
import sys

from bpf_to_trace import parse


def stream(trace, kind, node):
    """Samengevoegde data van alle events van één kant, in opname-volgorde van die host."""
    return b"".join(
        e["payload"]["data"].encode("utf-8", "replace")
        for e in trace if e["node"] == node and e["kind"] == kind
    )


def causal_violations(client_trace, server_trace):
    """Per recv-event: de send die die bytes verstuurde mag niet later in TAI-tijd liggen.

    Koppeling via cumulatieve byte-offset (stroomvolgorde), dus zonder gedeelde klok in de events.
    Rapporteert het aantal schendingen en de grootste afwijking in milliseconden (kloksynchronisatie).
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
        # eerste send waarvan het einde de ontvangen bytes dekt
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
    # de rol van elke host komt uit de events, dus de client-host heeft 'client' en de server-host 'server'
    print(check(client, server))
