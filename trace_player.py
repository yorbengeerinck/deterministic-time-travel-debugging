"""Speel een echte opname (uit bpf_to_trace.py) af in de dtr-simulator.

Elk opgenomen event wordt een initieel event op zijn eigen tijdstip. Daardoor
werken goto() en back() over de echte tijdlijn, en replay() controleert dat de
simulator exact dezelfde trace terug geeft als de opname.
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
