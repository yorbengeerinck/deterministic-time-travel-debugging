"""Zet de mappen met de modules op het pad, zodat de tests direct vanuit de root draaien."""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _d in ("replay", "simulator", "recorder", "tracers", "integrations", "experiments"):
    sys.path.insert(0, os.path.join(_ROOT, _d))
