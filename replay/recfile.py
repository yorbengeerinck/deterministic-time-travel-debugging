"""Reader for recorder recordings (binary): per record a 40 byte header, followed by datalen bytes of content.

Header (same layout as struct hdr in recorder.bpf.c and recorder.c):
  u64 tai, u32 pid, u32 tid, s32 fd, u32 kind, s64 len, u32 datalen, u32 pad
"""
import os
import struct
import sys

HDR = struct.Struct("<QIIiIqII")
KINDS = {1: "send", 2: "recv", 3: "accept", 4: "socket", 5: "close", 6: "clock", 7: "fork", 8: "tls", 9: "time"}


def read_bin(path):
    """All records as dicts, in order of TAI time. The clock reads from PATH.clock (if it exists) are added."""
    with open(path, "rb") as f:
        raw = f.read()
    if os.path.exists(path + ".clock"):
        raw += clock_records(path + ".clock")
    out, off = [], 0
    while off + HDR.size <= len(raw):
        tai, pid, tid, fd, kind, length, datalen, _ = HDR.unpack_from(raw, off)
        off += HDR.size
        data = raw[off:off + datalen]
        off += datalen
        out.append({"tai": tai, "pid": pid, "tid": tid, "fd": fd, "kind": KINDS.get(kind, str(kind)),
                    "len": length, "data": data})
    return sorted(out, key=lambda e: e["tai"])


def clock_records(path):
    """The records from a clock file of the shim: int64 counter, then records (an empty slot has time 0)."""
    with open(path, "rb") as f:
        count = struct.unpack("<q", f.read(8).ljust(8, bytes(1)))[0]
        raw = f.read(count * HDR.size)
    if len(raw) < count * HDR.size:
        lost = count - len(raw) // HDR.size
        print(f"clock file {path} full: the last {lost} clock reads were not stored", file=sys.stderr)
    records = (raw[i:i + HDR.size] for i in range(0, len(raw) - HDR.size + 1, HDR.size))
    return b"".join(r for r in records if HDR.unpack(r)[0])


def pack(tai, pid, tid, fd, kind, length, data=b""):
    """Make one record (for tests)."""
    return HDR.pack(tai, pid, tid, fd, kind, length, len(data), 0) + data
