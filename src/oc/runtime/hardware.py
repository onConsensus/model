"""Declared accelerator and memory pools for offline inference planning."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Accelerator(StrEnum):
    CPU = "cpu"
    METAL = "metal"
    CUDA = "cuda"


BACKENDS: dict[str, frozenset[Accelerator]] = {
    "fake": frozenset(Accelerator),
    "llama.cpp": frozenset(Accelerator),
    "mlx-lm": frozenset({Accelerator.METAL}),
    "vllm": frozenset({Accelerator.CUDA}),
}


@dataclass(frozen=True, slots=True)
class Hardware:
    """One execution target. Memory is the available pool for this target."""

    accelerator: Accelerator
    available_memory_bytes: int | None
