from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def test_consumer_mypy_resolves_lazy_root_exports_to_concrete_types(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[4]
    consumer = tmp_path / "consumer.py"
    consumer.write_text(
        """from typing import Literal

from stackemic import JobsConfig, Orbit, SchemaManagementConfig, Stackemic
from stackemic.adapters.sdk import Adapter, AdapterBuildResult, AdapterContext
from stackemic.databases import SQLite
from stackemic.plugins.sdk import PluginContext, PluginContribution
from stackemic.vectors import Embed, VectorModel


class Document(VectorModel):
    text: Embed[Literal["semantic"]]

reveal_type(Stackemic)
reveal_type(JobsConfig)
reveal_type(SchemaManagementConfig)
reveal_type(Document.text)
Stackemic("typed-consumer", stacks=[], adapters=["starlette"])


class Reports(Orbit):
    def __init__(self) -> None:
        super().__init__("reports")


class Stamps:
    name = "stamps"

    def build(self, ctx: PluginContext) -> PluginContribution:
        return PluginContribution()


class Queue(Adapter):
    name = "queue"

    def build(self, ctx: AdapterContext) -> AdapterBuildResult:
        raise NotImplementedError


Stackemic(
    "typed-classes",
    stacks=[],
    orbits=[Reports],
    plugins=[Stamps],
    disabled_plugins=[Stamps],
    adapters=[Queue],
    database=SQLite,
)
""",
        encoding="utf-8",
    )
    env = os.environ.copy()
    env["MYPYPATH"] = str(root / "packages/stackemic/src")

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "mypy",
            "--strict",
            "--follow-imports=normal",
            "--no-error-summary",
            str(consumer),
        ],
        cwd=root,
        capture_output=True,
        text=True,
        env=env,
        timeout=180,
    )

    output = result.stdout + result.stderr
    assert result.returncode == 0
    assert 'Revealed type is "Any"' not in output
    assert ") -> stackemic.runtime.stackemic.Stackemic" in output
    assert "stackemic.databases.sdk.adapter.DatabaseAdapter" in output
    assert "stackemic.adapters.sdk.adapter.Adapter" in output
    assert "stackemic.runtime.jobs.config.JobsConfig" in output
    assert "stackemic.runtime.services.schema_management.config.SchemaManagementConfig" in output
    assert "Revealed type is \"stackemic.vectors.model.Embed[Literal['semantic']]\"" in output
