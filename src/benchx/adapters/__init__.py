"""Harness adapters (harness-adapter.md). The contract is in `base`."""

from . import asv, gbench, pyperf, pytestbench

ADAPTERS = {m.NAME: m for m in (asv, gbench, pyperf, pytestbench)}


def get(name: str):
    """The adapter module registered under `name`, or None."""
    return ADAPTERS.get(name)
