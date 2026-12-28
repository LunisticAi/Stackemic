"""Two job applications that a root merges, for tests of one job policy per application."""

from __future__ import annotations

from typing import Any

from stackemic import POST, BaseModel, JobsConfig, NetworkContribution, Stack, Stackemic, job
from stackemic.databases import SQLite

from ._network_jobs import GATES
from .network_support import NETWORK_TEST_ACCESS

RAN: list[str] = []


class AlphaProbe(Stack(BaseModel)):
    __tablename__ = "alpha_policy_probes"

    name: str

    @POST("submit")
    def submit(
        self, name, *, key: str, requirements: dict[str, Any] | None = None
    ) -> dict[str, str]:
        handle = self.jobs.enqueue(
            AlphaProbe.run, {"name": name}, idempotency_key=key, requirements=requirements
        )
        return {"job_id": handle.id}

    @job(queue="runner")
    async def run(self, name) -> None:
        RAN.append(name)
        if name in GATES:
            await GATES[name].wait()
        async with self.job.finish("succeeded", "complete", {"name": name}):
            pass


class BetaProbe(Stack(BaseModel)):
    __tablename__ = "beta_policy_probes"

    name: str

    @POST("submit")
    def submit(
        self, name, *, key: str, requirements: dict[str, Any] | None = None
    ) -> dict[str, str]:
        handle = self.jobs.enqueue(
            BetaProbe.run, {"name": name}, idempotency_key=key, requirements=requirements
        )
        return {"job_id": handle.id}

    @job(queue="runner")
    async def run(self, name) -> None:
        RAN.append(name)
        if name in GATES:
            await GATES[name].wait()
        async with self.job.finish("succeeded", "complete", {"name": name}):
            pass


def child(
    tmp_path: Any,
    node: str,
    name: str,
    stack: type,
    contribution: NetworkContribution | None,
    **options: Any,
) -> Stackemic:
    return Stackemic(
        name,
        stacks=[stack],
        database=SQLite(str(tmp_path / f"{node}-{name}.db"), journal_mode="wal"),
        network_contribution=contribution,
        jobs=JobsConfig(),
        project_root=tmp_path,
        access=NETWORK_TEST_ACCESS,
        **options,
    )
