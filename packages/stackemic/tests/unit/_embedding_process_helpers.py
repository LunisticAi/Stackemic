"""Embedders that are importable inside spawned embedding worker processes."""

from __future__ import annotations

import os
import time
from pathlib import Path

from stackemic.embeddings import (
    DeterministicEmbedder,
    EmbeddingBatch,
    EmbeddingError,
    ProcessExecution,
)


class PidEmbedder(DeterministicEmbedder):
    """Returns the worker process id as the first vector value."""

    def __init__(self, dimensions: int = 3, *, execution=None, **options) -> None:
        super().__init__(dimensions, execution=execution or ProcessExecution(), **options)

    def spec(self):
        base = super().spec()
        return type(base)(f"{__name__}:{type(self).__name__}", dict(base.options))

    def embed(self, texts):
        return EmbeddingBatch([[float(os.getpid())] + [0.0] * (self.dimensions - 1) for _ in texts])


class ControlledEmbedder(PidEmbedder):
    """Blocks on texts that start with 'block' until a flag file exists; exits on 'crash'.

    Each construction appends the process id to `<control_dir>/inits`, so a test can count the
    worker processes that built the embedder. Each `load()` sleeps `load_seconds`, then
    appends the process id to `<control_dir>/loads`; it fails while `<control_dir>/fail-load`
    exists.
    """

    def __init__(
        self, dimensions: int = 3, *, control_dir: str = "", load_seconds: float = 0.0, **options
    ) -> None:
        super().__init__(dimensions, **options)
        self.control_dir = control_dir
        self.load_seconds = load_seconds
        if control_dir:
            with (Path(control_dir) / "inits").open("a") as inits:
                inits.write(f"{os.getpid()}\n")

    def spec(self):
        base = super().spec()
        return type(base)(
            base.factory,
            {**base.options, "control_dir": self.control_dir, "load_seconds": self.load_seconds},
        )

    def load(self) -> None:
        control = Path(self.control_dir)
        if (control / "fail-load").exists():
            raise EmbeddingError("The model cannot load", code="embedding_auth_failed")
        time.sleep(self.load_seconds)
        with (control / "loads").open("a") as loads:
            loads.write(f"{os.getpid()}\n")

    def embed(self, texts):
        control = Path(self.control_dir)
        for text in texts:
            if text.startswith("crash"):
                os._exit(1)
            if text.startswith("block"):
                (control / "started").write_text("1")
                deadline = time.monotonic() + 20
                while not (control / "release").exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
        return super().embed(texts)
