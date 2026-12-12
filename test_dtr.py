"""Tests voor determinisme, time-travel en replay."""
import copy
import os
import tempfile
import unittest

from dtr import DivergenceError, load, replay, save, trace_hash
from scenario import build, invariant


def run_full(seed, checkpoint_every=20):
    sim = build(seed, checkpoint_every=checkpoint_every)
    sim.run(max_steps=500)
    return sim


def opname(sim):
    fd, pad = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    try:
        save(sim, pad, scenario="test")
        return load(pad)
    finally:
        os.remove(pad)


class DeterminismTests(unittest.TestCase):
    def test_zelfde_seed_zelfde_trace(self):
        self.assertEqual(trace_hash(run_full(7).trace), trace_hash(run_full(7).trace))

    def test_checkpoints_veranderen_de_trace_niet(self):
        self.assertEqual(run_full(3, 1).trace, run_full(3, 1000).trace)


class TimeTravelTests(unittest.TestCase):
    def test_goto_gelijk_aan_vooruit_spelen(self):
        n = len(run_full(3).trace)
        for k in (1, n // 2, n - 1):
            fresh = build(3)
            while fresh.step < k and fresh.forward():
                pass
            sim = run_full(3)
            sim.goto(k)
            self.assertEqual((sim.now, sim.states), (fresh.now, fresh.states), f"stap {k}")

    def test_back_is_undo(self):
        sim = run_full(3)
        sim.goto(sim.step - 3)
        before = copy.deepcopy((sim.now, sim.states))  # forward muteert states in place
        sim.forward()
        sim.back()
        self.assertEqual((sim.now, sim.states), before)


class ReplayTests(unittest.TestCase):
    def test_replay_van_opname_slaagt(self):
        sim = build(7)
        hit = sim.run(invariant, max_steps=500)
        self.assertEqual(replay(build(7), opname(sim), invariant), hit)

    def test_andere_seed_geeft_divergentie(self):
        rec = opname(run_full(7))
        with self.assertRaises(DivergenceError):
            replay(build(8), rec)


if __name__ == "__main__":
    unittest.main()
