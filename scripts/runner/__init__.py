"""Campus Paper Downloader v2.0 dual-track runner engine."""

from .config import (
    EXIT_BLOCKED_HUMAN,
    EXIT_COOLING_OR_QUOTA,
    EXIT_ERROR,
    EXIT_OK,
    EXIT_QA_EARLY_STOP,
)

__all__ = [
    "EXIT_OK",
    "EXIT_ERROR",
    "EXIT_BLOCKED_HUMAN",
    "EXIT_COOLING_OR_QUOTA",
    "EXIT_QA_EARLY_STOP",
]
