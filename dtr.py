"""Deterministische simulator met opname, replay en time-travel.

Alle bronnen van niet-determinisme (virtuele klok, randomness, netwerklatentie)
lopen via deze simulator. Zelfde seed + zelfde code = bit-voor-bit dezelfde
trace, dus een opname is een reproduceerbare crash.
"""
import copy
import hashlib
import heapq
import json
import random


class DivergenceError(RuntimeError):
    """De replay wijkt af van de opname: code of scenario is veranderd."""


def trace_hash(trace):
    return hashlib.sha256(json.dumps(trace, sort_keys=True).encode()).hexdigest()


class Simulation:
    def __init__(self, seed, handlers, states, initial, latency=(1, 10), checkpoint_every=50):
        self.seed = seed
        self.handlers = handlers          # naam -> fn(sim, naam, state, kind, payload)
        self.init_states = states         # naam -> startstaat (dict)
        self.initial = initial            # lijst van (tijd, node, kind, payload)
        self.latency = latency
        self.checkpoint_every = checkpoint_every
        self.expected = None              # opname waar elke stap tegen gecontroleerd wordt
        self._reset()

    def _reset(self):
        self.now = 0
        self.step = 0
        self.seq = 0
        self.rng = random.Random(self.seed)
        self.queue = []
        self.states = copy.deepcopy(self.init_states)
        self.trace = []
        for t, node, kind, payload in self.initial:
            self._push(t, node, kind, payload)
        self.checkpoints = {0: self._snapshot()}

    # --- scheduling -----------------------------------------------------
    def _push(self, t, node, kind, payload):
        self.seq += 1  # seq maakt de volgorde van gelijktijdige events totaal
        heapq.heappush(self.queue, (t, self.seq, node, kind, payload))

    def send(self, src, dst, body):
        """Stuur een bericht met seedgestuurde latentie (kan dus van volgorde wisselen)."""
        lat = self.rng.randint(*self.latency)
        self._push(self.now + lat, dst, "msg", {"from": src, "body": body})

    def timer(self, node, delay, payload):
        self._push(self.now + delay, node, "timer", payload)

    # --- uitvoering -----------------------------------------------------
    def forward(self):
        """Voer precies een event uit. False als er niets meer te doen is."""
        if not self.queue:
            return False
        t, _, node, kind, payload = heapq.heappop(self.queue)
        self.now = t
        self.step += 1
        entry = {"step": self.step, "t": t, "node": node, "kind": kind, "payload": payload}
        self._verify(entry)
        self.trace.append(entry)
        self.handlers[node](self, node, self.states[node], kind, payload)
        if self.step % self.checkpoint_every == 0:
            self.checkpoints.setdefault(self.step, self._snapshot())
        return True

    def _verify(self, entry):
        if self.expected is None:
            return
        exp = self.expected[self.step - 1] if self.step <= len(self.expected) else None
        if exp != entry:
            raise DivergenceError(f"stap {self.step}: opname {exp} maar replay {entry}")

    def run(self, invariant=None, max_steps=10_000):
        """Speel vooruit tot de queue leeg is of de invariant faalt.

        Geeft (stap, melding) bij een schending, anders None.
        """
        while self.step < max_steps and self.forward():
            msg = invariant(self) if invariant else None
            if msg:
                return self.step, msg
        return None

    # --- time travel ----------------------------------------------------
    def goto(self, target):
        """Zet de simulatie in de toestand na `target` stappen.

        Start bij de dichtstbijzijnde checkpoint en speelt de rest opnieuw af.
        """
        base = max(s for s in self.checkpoints if s <= target)
        self._restore(base)
        while self.step < target and self.forward():
            pass

    def back(self):
        self.goto(max(0, self.step - 1))

    def _snapshot(self):
        return copy.deepcopy((self.now, self.step, self.seq, self.rng.getstate(), self.queue, self.states))

    def _restore(self, step):
        now, st, seq, rs, queue, states = copy.deepcopy(self.checkpoints[step])
        self.now, self.step, self.seq = now, st, seq
        self.rng.setstate(rs)
        self.queue, self.states = queue, states
        self.trace = self.trace[:step]


# --- opname en replay ---------------------------------------------------
def save(sim, path, scenario):
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"scenario": scenario, "seed": sim.seed,
                   "hash": trace_hash(sim.trace), "trace": sim.trace},
                  f, ensure_ascii=False, indent=1)


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def replay(sim, rec, invariant=None):
    """Speel de simulatie opnieuw af en controleer elke stap tegen de opname."""
    sim.expected = rec["trace"]
    hit = sim.run(invariant)
    if len(sim.trace) != len(rec["trace"]):
        raise DivergenceError(f"opname heeft {len(rec['trace'])} stappen, replay {len(sim.trace)}")
    return hit
