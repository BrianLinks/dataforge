"""Tiny seeded property-testing helper so the suite runs with the stdlib alone.

When ``hypothesis`` is installed, ``tests/test_hypothesis.py`` adds shrinking-capable
versions of the same properties.
"""
from __future__ import annotations

import random
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")


def forall(gen: Callable[[random.Random], T], prop: Callable[[T], None],
           runs: int = 200, seed: int = 1234) -> None:
    rng = random.Random(seed)
    for i in range(runs):
        sample = gen(rng)
        try:
            prop(sample)
        except AssertionError as exc:
            raise AssertionError(f"property failed on run {i} (seed={seed}): {sample!r}\n{exc}") from exc
