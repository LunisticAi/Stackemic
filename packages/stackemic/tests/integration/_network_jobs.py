"""Shared stack and helpers for routed-job tests."""

from __future__ import annotations

import asyncio
from typing import Any

from stackemic import POST, BaseModel, Session, Stack, job

EVENTS: list[dict[str, Any]] = []
GATES: dict[str, asyncio.Event] = {}
STARTED: dict[str, asyncio.Event] = {}


class NetJobProbe(Stack(BaseModel)):
    __tablename__ = "net_job_probes"

    name: str

    @POST("submit")
    def submit(
        self,
        name,
        *,
        key: str,
        queue: str | None = None,
        requirements: dict[str, Any] | None = None,
        placement_timeout_seconds: float | None = None,
    ) -> dict[str, str]:
        Session.add(NetJobProbe(name=name))
        extra: dict[str, Any] = {}
        if queue is not None:
            extra["queue"] = queue
        if requirements is not None:
            extra["requirements"] = requirements
        if placement_timeout_seconds is not None:
            extra["placement_timeout_seconds"] = placement_timeout_seconds
        handle = self.jobs.enqueue(NetJobProbe.run, {"name": name}, idempotency_key=key, **extra)
        return {"job_id": handle.id, "state": handle.state}

    @POST("submit_local")
    def submit_local(
        self,
        name,
        *,
        key: str,
        queue: str | None = None,
        requirements: dict[str, Any] | None = None,
        placement_timeout_seconds: float | None = None,
    ) -> dict[str, str]:
        handle = self.jobs.enqueue(
            NetJobProbe.local_run,
            {"name": name},
            idempotency_key=key,
            queue=queue,
            requirements=requirements,
            placement_timeout_seconds=placement_timeout_seconds,
        )
        return {"job_id": handle.id, "state": handle.state}

    @POST("submit_declared")
    def submit_declared(self, name, *, key: str, queue: str | None = None) -> dict[str, str]:
        extra: dict[str, Any] = {} if queue is None else {"queue": queue}
        handle = self.jobs.enqueue(
            NetJobProbe.declared_run, {"name": name}, idempotency_key=key, **extra
        )
        return {"job_id": handle.id, "state": handle.state}

    @POST("submit_then_fail")
    def submit_then_fail(self, name, *, key: str) -> None:
        self.jobs.enqueue(NetJobProbe.run, {"name": name}, idempotency_key=key)
        raise RuntimeError("request failed")

    @job
    async def run(self, name) -> None:
        network = getattr(self.app, "network", None)
        EVENTS.append(
            {
                "name": name,
                "node": None if network is None else network.node_id,
                "origin": self.job.origin_node,
            }
        )
        if name in STARTED:
            STARTED[name].set()
        if name.startswith("nap"):
            await asyncio.sleep(0.3)
        if name.startswith("boom"):
            raise RuntimeError("boom")
        if name in GATES:
            while not GATES[name].is_set():
                await asyncio.sleep(0.01)
                await self.job.raise_if_cancelled()
        async with self.job.finish("succeeded", "complete", {"name": name}):
            pass

    @POST("submit_stage")
    def submit_stage(self, name, *, key: str, fail: bool = False) -> dict[str, str]:
        handle = self.jobs.enqueue(
            NetJobProbe.stage, {"name": name, "fail": fail}, idempotency_key=key, max_attempts=1
        )
        return {"job_id": handle.id, "state": handle.state}

    @job
    async def stage(self, name, fail) -> None:
        async with self.job.checkpoint("staged", {"name": name}) as checkpoint:
            if checkpoint.apply:
                Session.add(NetJobProbe(name=name))
                self.jobs.enqueue(
                    NetJobProbe.run,
                    {"name": name},
                    idempotency_key=f"routed:{name}",
                    requirements={"labels": ["gpu"]},
                    placement_timeout_seconds=120,
                )
            if fail:
                raise RuntimeError("boundary failed")
        async with self.job.finish("succeeded", "complete", {"name": name}):
            pass

    @job(queue="gpu")
    async def declared_run(self, name) -> None:
        async with self.job.finish("succeeded", "complete", {"name": name}):
            pass

    @job
    async def local_run(self, name) -> None:
        EVENTS.append({"name": name, "local": True})
        async with self.job.finish("succeeded", "complete", {"name": name}):
            pass


def reset() -> None:
    EVENTS.clear()
    GATES.clear()
    STARTED.clear()
