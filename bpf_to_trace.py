"""Zet bpftrace-uitvoer om naar een dtr-opname met een gedeelde tijdlijn.

Leest uprobe_bpf.txt en schrijft opname_echt.json in het dtr-formaat.
- Maps @ev en @clk hebben sleutel (nsecs, tid).
- Identiteit van een proces is de pid die bpftrace ziet (host-niveau, uniek op de kernel).
  Binnen een container of pid-namespace is de app-pid vaak anders (bv. 1); die staat in
  payload["apppid"], afkomstig uit de @gp-map (getpid() van het proces zelf).
- Rollen komen uit de events: wie send doet is client, wie recv doet is server.
- Regels die niet te parsen zijn of een pid zonder @gp-koppeling geven een fout.
"""
import json
import re
import sys

from dtr import trace_hash

LINE = re.compile(r"^@(ev|clk)\[(\d+), (\d+)\]: \((.*)\)$", re.S)
GP = re.compile(r"^@gp\[(\d+), (\d+)\]: \((\d+), (\d+)\)$", re.S)


RECORD_START = re.compile(r"(?m)^(?=@\w+\[)")  # elke map begint een record; onbekende maps (@sock) worden overgeslagen


TAI = re.compile(r"^@tai\[(\d+), (\d+)\]: (\d+)$")


def parse(bpf_text):
    entries = {}  # (map, t, tid) -> body; bpftrace print elke map dubbel
    apppid = {}   # bpftrace-pid -> app-pid (getpid() van het proces)
    tai = {}      # (t, tid) -> TAI-tijd (NTP-gesynchroniseerd, vergelijkbaar tussen hosts)
    # Een record begint bij een regel die met @ev[, @clk[ of @gp[ begint. Ruwe bytes in de inhoud
    # (bv. DNS) kunnen een newline bevatten; daarom splitsen we op records, niet op regels.
    for record in RECORD_START.split(bpf_text):
        record = record.strip()
        if not record:
            continue
        if record.startswith("@tai["):
            hit = TAI.match(record)
            if hit:
                tai[(int(hit.group(1)), int(hit.group(2)))] = int(hit.group(3))
            continue
        if record.startswith("@gp["):
            hit = GP.match(record)
            if not hit:
                raise ValueError(f"onleesbare @gp-regel: {record[:80]!r}")
            _, _, bpf_pid, app = hit.groups()
            apppid[bpf_pid] = app
            continue
        if not record.startswith(("@ev[", "@clk[")):
            continue  # kopregel van bpftrace of een lege regel
        hit = LINE.match(record)
        if not hit:
            raise ValueError(f"onleesbaar bpftrace-record: {record[:80]!r}")
        mapname, t, tid, body = hit.groups()
        entries[(mapname, int(t), int(tid))] = body

    def app_of(bpf_pid):
        if bpf_pid not in apppid:
            raise ValueError(f"pid {bpf_pid} heeft geen @gp-koppeling")
        return apppid[bpf_pid]

    ev_rows, clk_rows = [], []
    for (mapname, t, tid), body in entries.items():
        if mapname == "ev":
            kind, pid, fd, length, data = body.split(", ", 4)
            length = int(length)
            payload = {"pid": pid, "apppid": app_of(pid), "tid": int(tid), "fd": int(fd),
                       "len": length, "data": data,
                       "truncated": len(data.encode()) < length}  # str() knipt af op 64 bytes
            if (int(t), int(tid)) in tai:
                payload["tai"] = tai[(int(t), int(tid))]
            ev_rows.append((t, tid, pid, kind, payload))
        else:
            pid, sec, nsec = body.split(", ")
            payload = {"pid": pid, "apppid": app_of(pid), "tid": int(tid),
                       "sec": int(sec), "nsec": int(nsec)}
            clk_rows.append((t, tid, pid, "clock", payload))

    roles = {}
    for _, _, pid, kind, _ in ev_rows:
        if kind == "send":
            roles[pid] = "client"
        elif kind == "recv":
            roles[pid] = "server"

    rows = [(t, tid, roles[pid], kind, payload)
            for t, tid, pid, kind, payload in ev_rows + clk_rows if pid in roles]
    rows.sort(key=lambda r: (r[0], r[1]))
    return [{"step": i + 1, "t": t, "node": node, "kind": kind, "payload": payload}
            for i, (t, _, node, kind, payload) in enumerate(rows)]


def app_pids(app_text):
    """Pids zoals de testservice ze zelf meldt."""
    m = re.search(r"PIDS server=(\d+) clients=([\d,]+)", app_text)
    if not m:
        return None
    return {"server": m.group(1), "clients": set(m.group(2).split(","))}


def save_trace(trace, path, scenario):
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"scenario": scenario, "seed": None, "hash": trace_hash(trace), "trace": trace},
                  f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    # gebruik: python3 bpf_to_trace.py [bpf-uitvoer] [opname.json]
    bpf_in = sys.argv[1] if len(sys.argv) > 1 else "uprobe_bpf.txt"
    json_out = sys.argv[2] if len(sys.argv) > 2 else "opname_echt.json"
    # errors="replace": ruwe bytes (bv. DNS-queries van een container) mogen de parser niet stoppen
    with open(bpf_in, encoding="utf-8", errors="replace") as f:
        trace = parse(f.read())
    save_trace(trace, json_out, scenario="tcp-echt")
    counts = {}
    for e in trace:
        counts[(e["node"], e["kind"])] = counts.get((e["node"], e["kind"]), 0) + 1
    for (node, kind), n in sorted(counts.items()):
        print(f"{node:7} {kind:6} {n}")
    truncated = sum(1 for e in trace if e["payload"].get("truncated"))
    print(f"totaal {len(trace)} events, {truncated} afgekapte inhouden, geschreven naar {json_out}")
