"""Wordt door Python automatisch geladen als deze map op PYTHONPATH staat (alleen bij de opname: PYTHONPATH=... TAG=1).
Zet de asyncio-TLS-haak (dtrtag) aan; de service zelf hoeft er niets van te weten, behalve tag_request().
"""
import dtrtag  # noqa: F401
