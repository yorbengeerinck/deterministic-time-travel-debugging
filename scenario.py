"""Voorbeeldscenario: orders die lopen over coordinator, inventory en betalingen.

Bewuste bug: de coordinator let niet op de status 'failed' als er een late 'ok'
binnenkomt. Komt de timeout eerder dan de laatste 'ok', dan wordt een order
gecompenseerd en daarna alsnog 'committed'. Dat is een race die bij sommige
seeds optreedt en bij een gewone debugger verdwijnt: een klassieke Heisenbug.
"""
from dtr import Simulation

TIMEOUT = 25
ORDERS = ["o1", "o2", "o3"]
PARTICIPANTS = ("inventory", "payments")


def coordinator(sim, me, st, kind, payload):
    if kind == "timer":
        oid = payload["order"]
        if st["orders"][oid]["status"] == "pending":
            st["orders"][oid]["status"] = "failed"
            for dst in PARTICIPANTS:
                sim.send(me, dst, {"type": "compensate", "order": oid})
        return
    body = payload["body"]
    oid = body["order"]
    if body["type"] == "order":
        st["orders"][oid] = {"status": "pending", "got": []}
        for dst in PARTICIPANTS:
            sim.send(me, dst, {"type": "reserve", "order": oid})
        sim.timer(me, TIMEOUT, {"order": oid})
    elif body["type"] == "ok":
        o = st["orders"][oid]
        if payload["from"] not in o["got"]:
            o["got"].append(payload["from"])
        if len(o["got"]) == len(PARTICIPANTS):
            o["status"] = "committed"  # BUG: 'failed' had moeten blijven staan


def participant(sim, me, st, kind, payload):
    if kind != "msg":
        return
    body = payload["body"]
    oid = body["order"]
    if body["type"] == "reserve":
        if oid in st["compensated"]:
            return  # compensatie kwam eerst aan: niet meer reserveren
        st["active"].append(oid)
        sim.send(me, "coordinator", {"type": "ok", "order": oid})
    elif body["type"] == "compensate":
        st["compensated"].append(oid)
        if oid in st["active"]:
            st["active"].remove(oid)


def build(seed, checkpoint_every=20):
    handlers = {"coordinator": coordinator, "inventory": participant, "payments": participant}
    states = {
        "coordinator": {"orders": {}},
        "inventory": {"active": [], "compensated": []},
        "payments": {"active": [], "compensated": []},
    }
    initial = [(5 * i, "coordinator", "msg", {"from": "client", "body": {"type": "order", "order": oid}})
               for i, oid in enumerate(ORDERS)]
    return Simulation(seed, handlers, states, initial, latency=(1, 15), checkpoint_every=checkpoint_every)


def invariant(sim):
    """Een committed order moet bij elke deelnemer nog actief zijn."""
    for oid, o in sim.states["coordinator"]["orders"].items():
        if o["status"] != "committed":
            continue
        for svc in PARTICIPANTS:
            if oid not in sim.states[svc]["active"]:
                return f"{oid} is committed maar niet actief bij {svc}"
    return None
