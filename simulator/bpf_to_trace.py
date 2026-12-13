"""Turn bpftrace output into a dtr recording with a shared timeline.

Reads uprobe_bpf.txt and writes opname_echt.json in the dtr format.
- Maps @ev and @clk have the key (nsecs, tid).
- The identity of a process is the pid bpftrace sees (host level, unique on the kernel).
  Inside a container or pid namespace the app pid is often different (e.g. 1); it is in
  payload["apppid"], taken from the @gp map (getpid() of the process itself).
- Roles come from the events: who sends is client, who receives is server.
- Lines that cannot be parsed or a pid without @gp link raise an error.
"""
import json
import re
import sys

from dtr import trace_hash

LINE = re.compile(r"^@(ev|clk)\[(\d+), (\d+)\]: \((.*)\)$", re.S)
GP = re.compile(r"^@gp\[(\d+), (\d+)\]: \((\d+), (\d+)\)$", re.S)


RECORD_START = re.compile(r"(?m)^(?=@\w+\[)")  # every map starts a record; unknown maps (@sock) are skipped


TAI = re.compile(r"^@tai\[(\d+), (\d+)\]: (\d+)$")


def parse(bpf_text):
    entries = {}  # (map, t, tid) -> body; bpftrace prints every map twice
    apppid = {}   # bpftrace pid -> app pid (getpid() of the process)
    tai = {}      # (t, tid) -> TAI time (NTP synchronised, comparable between hosts)
    # A record starts at a line beginning with @ev[, @clk[ or @gp[. Raw bytes in the content
    # (e.g. DNS) can contain a newline; so we split on records, not on lines.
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
            continue  # header line of bpftrace or an empty line
        hit = LINE.match(record)
        if not hit:
            raise ValueError(f"unreadable bpftrace record: {record[:80]!r}")
        mapname, t, tid, body = hit.groups()
        entries[(mapname, int(t), int(tid))] = body

    def app_of(bpf_pid):
        if bpf_pid not in apppid:
            raise ValueError(f"pid {bpf_pid} has no @gp link")
        return apppid[bpf_pid]

    ev_rows, clk_rows = [], []
    for (mapname, t, tid), body in entries.items():
        if mapname == "ev":
            kind, pid, fd, length, data = body.split(", ", 4)
            length = int(length)
            payload = {"pid": pid, "apppid": app_of(pid), "tid": int(tid), "fd": int(fd),
                       "len": length, "data": data,
                       "truncated": len(data.encode()) < length}  # str() cuts off at 64 bytes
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
    """Pids as the test service reports them itself."""
    m = re.search(r"PIDS server=(\d+) clients=([\d,]+)", app_text)
    if not m:
        return None
    return {"server": m.group(1), "clients": set(m.group(2).split(","))}


def save_trace(trace, path, scenario):
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"scenario": scenario, "seed": None, "hash": trace_hash(trace), "trace": trace},
                  f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    # usage: python3 bpf_to_trace.py [bpf output] [recording.json]
    bpf_in = sys.argv[1] if len(sys.argv) > 1 else "uprobe_bpf.txt"
    json_out = sys.argv[2] if len(sys.argv) > 2 else "opname_echt.json"
    # errors="replace": raw bytes (e.g. DNS queries of a container) must not stop the parser
    with open(bpf_in, encoding="utf-8", errors="replace") as f:
        trace = parse(f.read())
    save_trace(trace, json_out, scenario="tcp-echt")
    counts = {}
    for e in trace:
        counts[(e["node"], e["kind"])] = counts.get((e["node"], e["kind"]), 0) + 1
    for (node, kind), n in sorted(counts.items()):
        print(f"{node:7} {kind:6} {n}")
    truncated = sum(1 for e in trace if e["payload"].get("truncated"))
    print(f"total {len(trace)} events, {truncated} truncated contents, written to {json_out}")
