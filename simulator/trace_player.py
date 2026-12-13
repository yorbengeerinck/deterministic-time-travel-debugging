"""Play a real recording (from bpf_to_trace.py) in the dtr simulator.

Every recorded event becomes an initial event at its own time. That way goto() and back() work over the real
timeline, and replay() checks that the simulator returns exactly the same trace as the recording.
"""
from dtr import Simulation


def player(sim, me, st, kind, payload):
    st["events"] += 1
    if "len" in payload:
        st["bytes"] += payload["len"]


def build(trace, checkpoint_every=2):
    nodes = sorted({e["node"] for e in trace})
    handlers = {n: player for n in nodes}
    states = {n: {"events": 0, "bytes": 0} for n in nodes}
    initial = [(e["t"], e["node"], e["kind"], e["payload"]) for e in trace]
    return Simulation(0, handlers, states, initial, checkpoint_every=checkpoint_every)
