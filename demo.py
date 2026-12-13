"""Find, record, replay and debug the race from scenario.py."""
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
    print(f"{len(hits)} of {len(seeds)} seeds show the race")
    for seed, (step, msg) in list(hits.items())[:5]:
        print(f"  seed {seed}: step {step}: {msg}")
    if not hits:
        return

    seed, (crash, msg) = next(iter(hits.items()))

    # 1. Recording: record the run up to the violation
    sim = build(seed)
    sim.run(invariant, max_steps=500)
    path = os.path.join(HERE, f"opname_seed{seed}.json")
    save(sim, path, scenario="order-race")
    print(f"\nRecording written to {path}")

    # 2. Replay: play the recording again, compared step by step
    hit = replay(build(seed), load(path), invariant)
    print(f"Replay identical: crash again at step {hit[0]} ({hit[1]})")

    # 3. Time travel: rewind around the crash
    print("\nTime travel around the crash:")
    for s in range(max(1, crash - 6), crash + 1):
        sim.goto(s)
        e = sim.trace[-1]
        print(f"  step {s:3} t={e['t']:3} {e['node']:11} {e['kind']:5} {e['payload']}")
        print(f"             coordinator: {sim.states['coordinator']['orders']}")

    # 4. Heisenbug check: tracing and checkpoints must not change the outcome
    a = build(seed, checkpoint_every=1)
    a.run(invariant, max_steps=500)
    b = build(seed, checkpoint_every=10_000)
    b.run(invariant, max_steps=500)
    print(f"\nSame trace with dense and without checkpoints: {trace_hash(a.trace) == trace_hash(b.trace)}")


if __name__ == "__main__":
    main()
