"""Zoek, leg vast, speel na en debug de race uit scenario.py."""
import os

from dtr import load, replay, save, trace_hash
from scenario import build, invariant

HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    seeds = range(300)
    hits = {}
    for seed in seeds:
        r = build(seed).run(invariant, max_steps=500)
        if r:
            hits[seed] = r
    print(f"{len(hits)} van {len(seeds)} seeds tonen de race")
    for seed, (step, msg) in list(hits.items())[:5]:
        print(f"  seed {seed}: stap {step}: {msg}")
    if not hits:
        return

    seed, (crash, msg) = next(iter(hits.items()))

    # 1. Opname: leg de run vast tot aan de schending
    sim = build(seed)
    sim.run(invariant, max_steps=500)
    path = os.path.join(HERE, f"opname_seed{seed}.json")
    save(sim, path, scenario="order-race")
    print(f"\nOpname geschreven naar {path}")

    # 2. Replay: speel de opname opnieuw af, stap voor stap vergeleken
    hit = replay(build(seed), load(path), invariant)
    print(f"Replay identiek: crash opnieuw op stap {hit[0]} ({hit[1]})")

    # 3. Time travel: spoel terug rond de crash
    print("\nTime travel rond de crash:")
    for s in range(max(1, crash - 6), crash + 1):
        sim.goto(s)
        e = sim.trace[-1]
        print(f"  stap {s:3} t={e['t']:3} {e['node']:11} {e['kind']:5} {e['payload']}")
        print(f"             coordinator: {sim.states['coordinator']['orders']}")

    # 4. Heisenbug-check: tracing en checkpoints mogen de uitkomst niet veranderen
    a = build(seed, checkpoint_every=1)
    a.run(invariant, max_steps=500)
    b = build(seed, checkpoint_every=10_000)
    b.run(invariant, max_steps=500)
    print(f"\nZelfde trace met dichte en zonder checkpoints: {trace_hash(a.trace) == trace_hash(b.trace)}")


if __name__ == "__main__":
    main()
