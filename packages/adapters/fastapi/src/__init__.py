"""External FastAPI adapter package."""

from .adapter import FastAPIAdapter
from .metrics import install_metrics

__all__ = [
    "FastAPIAdapter",
    "install_metrics",
]
