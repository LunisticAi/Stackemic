"""Graphics memory across jobs, worker processes, and nodes, with cards that the test sets."""

from __future__ import annotations

import asyncio
import importlib
import itertools
import os
import sys
import textwrap
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, AsyncIterator

import httpx
import pytest

pytest.importorskip("cryptography")

from stackemic import POST, BaseModel, JobsConfig, Stack, job
from stackemic.adapters.sdk.lifespan import application_lifespan_for
from stackemic.core.errors.types import StackemicError
from stackemic.mesh import (
    CapacityRefusal,
    GraphicsCard,
    JobOffer,
    LocalNetwork,
    NodeCapacity,
    NodeView,
    ResourceSample,
    most_room,
)
from stackemic.mesh.resources import JobDemand
from stackemic.runtime.boot.app.lifespan import build_lifespan_context
from stackemic.runtime.workers.relay import MainRelay
from stackemic.runtime.workers.source import load_worker_pools
from stackemic.runtime.workers.wire import WorkerCodec

from ._network_helpers import (
    eventually,
    introduce,
    make_app,
    make_network,
    new_network_seed,
    provision,
    running,
)

GIB = 1024**3
RAN: list[tuple[str, str | None]] = []
FREE: dict[str, int | None] = {}
MODEL: dict[str, Any] = {}


class CardProbe(Stack(BaseModel)):
    __tablename__ = "card_probes"

    name: str

    @POST("submit")
    def submit(self, name: str, *, requirements: dict[str, Any] | None = None) -> dict[str, str]:
        handle = self.jobs.enqueue(
            CardProbe.run, {"name": name}, idempotency_key=name, requirements=requirements
        )
        return {"job_id": handle.id}

    @POST("submit_local")
    def submit_local(
        self, name: str, *, requirements: dict[str, Any] | None = None
    ) -> dict[str, str]:
        handle = self.jobs.enqueue(
            CardProbe.local, {"name": name}, idempotency_key=name, requirements=requirements
        )
        return {"job_id": handle.id}

    @job(queue="runner")
    async def run(self, name: str) -> None:
        RAN.append((self.app.network.node_id, self.job.card_id))
        async with self.job.finish("succeeded", "done", {"name": name}):
            pass

    @job(requirements={"gpu_memory_bytes": 8 * GIB})
    async def local(self, name: str) -> None:
        ledger = self.app.network.ledger
        RAN.append(("local", self.job.card_id))
        FREE["loading"] = ledger.current().cards[0].free_bytes
        MODEL["free"] = 8
        self.job.loaded()
        await eventually(lambda: ledger.current().cards[0].free_bytes == 8 * GIB)
        FREE["loaded"] = ledger.current().cards[0].free_bytes
        async with self.job.finish("succeeded", "done", {"name": name}):
            pass


@pytest.fixture(autouse=True)
def _reset() -> None:
    RAN.clear()
    FREE.clear()
    MODEL.clear()


def card(free: float, card_id: str = "a", total: float = 16) -> GraphicsCard:
    return GraphicsCard(card_id, "Probe", "test", int(total * GIB), int(free * GIB))


def capacity(*cards: Any, **options: Any) -> NodeCapacity:
    """Eight CPUs, and cards that a function or a list of values gives."""

    reader = cards[0] if cards and callable(cards[0]) else lambda: cards
    return NodeCapacity(
        max_cpus=8,
        max_memory_bytes=64 * GIB,
        sample=lambda: ResourceSample(cpus_used=1.0, memory_free_bytes=60 * GIB),
        card_readers=(reader,),
        **options,
    )


def node(
    tmp_path: Path,
    name: str,
    local: LocalNetwork | None = None,
    seed: bytes | None = None,
    *,
    queues: tuple[str, ...] = (),
    **network: Any,
) -> Any:
    app = make_app(
        tmp_path,
        name,
        app_name="cards-app",
        stacks=[CardProbe],
        network=make_network(
            local,
            roles=("runner",) if queues else ("client",),
            queues=queues,
            job_permissions=("client",),
            claim_lease_seconds=10.0,
            **network,
        ),
        jobs=JobsConfig(poll_interval_seconds=0.01, retry_delay_seconds=0),
        policy_defaults={"auth": {"enabled": False}},
    )
    if seed is not None:
        provision(app, seed)
    return app


def cluster(tmp_path: Path, *runners: dict[str, Any]) -> tuple[Any, list[Any]]:
    local, seed = LocalNetwork(), new_network_seed()
    origin = node(tmp_path, "origin", local, seed)
    pool = [
        node(tmp_path, f"runner{index}", local, seed, **{"queues": ("runner",), **options})
        for index, options in enumerate(runners)
    ]
    for one, other in itertools.permutations([origin, *pool], 2):
        introduce(one, other)
    return origin, pool


def seen(app: Any, other: Any) -> Any:
    return next(
        (view for view in app.network.peers.nodes() if view.node_id == other.network.node_id), None
    )


async def know_each_other(*apps: Any) -> None:
    """Every node has the state of the others, and the cards of those that publish them."""

    await eventually(
        lambda: all(
            (view := seen(one, other)) is not None
            and view.state in ("connected", "alive")
            and (other.network.ledger is None or view.resources.cards is not None)
            for one, other in itertools.permutations(apps, 2)
        ),
        timeout=15,
    )


# ---- routing


async def test_a_job_goes_only_to_the_node_with_one_card_that_fits(tmp_path: Path) -> None:
    origin, (two_small, large) = cluster(
        tmp_path,
        {"capacity": capacity(card(8, "a", 8), card(8, "b", 8))},
        {"capacity": capacity(card(6, "small"), card(14, "large"))},
    )
    async with running(origin, two_small, large):
        await know_each_other(origin, two_small, large)
        for index in range(3):
            result = await origin.astack(CardProbe).submit(
                name=f"job{index}", requirements={"gpu_memory_bytes": 12 * GIB}
            )
            await eventually(
                lambda: origin.jobs.get(result["job_id"]).state == "succeeded", timeout=15
            )

        assert RAN == [(large.network.node_id, "large")] * 3


async def test_a_job_goes_only_to_a_node_with_a_card_of_its_vendor(tmp_path: Path) -> None:
    def cards_of(vendor: str) -> dict[str, Any]:
        return {"capacity": capacity(replace(card(8, vendor), vendor=vendor))}

    origin, (amd, nvidia) = cluster(tmp_path, cards_of("amd"), cards_of("nvidia"))
    async with running(origin, amd, nvidia):
        await know_each_other(origin, amd, nvidia)
        needs = {"gpu_memory_bytes": 2 * GIB, "gpu_vendor": "nvidia"}

        ranked = {p.node_id: p for p in origin.network.api.rank(CardProbe.run, requirements=needs)}

        assert ranked[amd.network.node_id].reason == "has no graphics card of nvidia"
        assert ranked[amd.network.node_id].score is None
        assert ranked[nvidia.network.node_id].score is not None


async def test_explain_and_rank_tell_that_no_card_fits(tmp_path: Path) -> None:
    origin, (runner, silent) = cluster(
        tmp_path, {"capacity": capacity(card(8, "a"), card(8, "b"))}, {}
    )
    async with running(origin, runner, silent):
        await know_each_other(origin, runner, silent)
        needs = {"gpu_memory_bytes": 12 * GIB}
        job_id = (await origin.astack(CardProbe).submit(name="big", requirements=needs))["job_id"]

        explained = {p.node_id: p.reason for p in origin.network.api.jobs.explain(job_id)}
        ranked = origin.network.api.rank(CardProbe.run, requirements=needs)

        assert explained == {p.node_id: p.reason for p in ranked}
        assert explained[runner.network.node_id] == "has not enough graphics memory"
        assert explained[origin.network.node_id] == "publishes no capacity"
        origin.jobs.cancel(job_id)


def model_first(offer: JobOffer, node: NodeView) -> float | None:
    """The example of the documentation: prefer a node that holds the model of the job."""

    if offer.requirements["model"] in node.advertised.get("models", ()):
        return 2.0
    room = JobDemand(gpu_memory_bytes=offer.requirements["model_bytes"])
    return most_room(offer, node) if node.resources.fitting_cards(room) else None


async def test_a_job_finds_the_node_that_already_holds_its_model(tmp_path: Path) -> None:
    held: dict[str, Any] = {}
    origin, (warm, empty) = cluster(
        tmp_path,
        {
            "capacity": capacity(card(16)),
            "advertise": {"models": lambda: sorted(held)},
            "routing": model_first,
        },
        {"capacity": capacity(card(16)), "routing": model_first},
    )
    async with running(origin, warm, empty):
        held["m"] = warm.network.api.capacity.try_reserve(gpu_memory_bytes=12 * GIB)
        assert held["m"]
        await know_each_other(origin, warm, empty)
        await eventually(lambda: seen(empty, warm).advertised.get("models") == ["m"])
        needs = {"model": "m", "model_bytes": 12 * GIB}
        for index in range(3):
            result = await origin.astack(CardProbe).submit(name=f"job{index}", requirements=needs)
            await eventually(
                lambda: origin.jobs.get(result["job_id"]).state == "succeeded", timeout=15
            )

        assert {node_id for node_id, _card in RAN} == {warm.network.node_id}


async def test_a_steady_card_makes_no_new_record(tmp_path: Path) -> None:
    noise = itertools.cycle((0.0, 0.3, -0.3))
    origin, (runner,) = cluster(
        tmp_path,
        {"capacity": capacity(lambda: (card(8 + next(noise)),), card_interval_seconds=0.01)},
    )
    async with running(origin, runner):
        await know_each_other(origin, runner)
        await asyncio.sleep(0.5)
        version = origin.network.peers.record_version(runner.network.node_id)
        await asyncio.sleep(0.5)
        assert origin.network.peers.record_version(runner.network.node_id) == version


# ---- nodes without a queue or without a network


async def test_a_node_without_a_queue_publishes_reserves_and_takes_no_job(tmp_path: Path) -> None:
    origin, (idle,) = cluster(tmp_path, {"capacity": capacity(card(16)), "queues": ()})
    async with running(origin, idle):
        await know_each_other(origin, idle)
        assert seen(origin, idle).queues == ()

        held = idle.network.api.capacity.try_reserve(gpu_memory_bytes=8 * GIB)
        await eventually(lambda: seen(origin, idle).resources.cards[0].free_bytes == 8 * GIB)
        held.release()
        await eventually(lambda: seen(origin, idle).resources.cards[0].free_bytes == 16 * GIB)

        job_id = (await origin.astack(CardProbe).submit(name="none"))["job_id"]
        reasons = {p.node_id: p.reason for p in origin.network.api.jobs.explain(job_id)}
        assert reasons[idle.network.node_id] == "does not pull the queue runner"
        assert origin.network.api.rank(CardProbe.submit)[0].node_id == idle.network.node_id
        origin.jobs.cancel(job_id)


async def test_a_node_that_has_not_joined_measures_and_reserves(tmp_path: Path) -> None:
    free = [16.0]
    app = node(tmp_path, "alone", capacity=capacity(lambda: (card(free[0]),)))
    async with build_lifespan_context(app)(app.app):
        api = app.network.api
        assert api.state == "not_joined"
        ledger = app.network.ledger
        with api.capacity.try_reserve(gpu_memory_bytes=8 * GIB) as held:
            assert held.card_id == "a"
            free[0] = 8.0
            held.loaded()
            assert ledger.current().cards[0].free_bytes == 8 * GIB
            await eventually(lambda: ledger._sample.memory_free_bytes is not None)
            # Read long before the ten seconds of the interval; the memory is in one number only.
            await eventually(lambda: ledger._cards[0][0].free_bytes == 8 * GIB)
            assert ledger.current().cards[0].free_bytes == 8 * GIB
            assert api.capacity.try_reserve(gpu_memory_bytes=9 * GIB) == CapacityRefusal(
                "not enough graphics memory", 8 * GIB
            )
        assert ledger._entries == {}
    assert app.network._tasks == []
    app.database_runtime.engine.dispose()


def test_a_reservation_after_a_release_reads_the_card_again(tmp_path: Path) -> None:
    free = [16.0]
    app = node(tmp_path, "again", capacity=capacity(lambda: (card(free[0]),)))
    reserve = app.network.api.capacity.try_reserve
    held = reserve(gpu_memory_bytes=12 * GIB)
    free[0] = 4.0
    held.loaded()
    assert app.network.monitor._cards_wanted
    app.network.monitor._measure()
    assert not reserve(gpu_memory_bytes=8 * GIB)

    free[0] = 16.0
    held.release()

    assert app.network.monitor._cards_wanted  # a running monitor reads it soon
    assert reserve(gpu_memory_bytes=8 * GIB)


def test_a_first_reservation_sees_the_memory_of_other_programs(tmp_path: Path) -> None:
    app = node(tmp_path, "first", capacity=capacity(card(5)))

    refused = app.network.api.capacity.try_reserve(gpu_memory_bytes=8 * GIB)

    assert refused == CapacityRefusal("not enough graphics memory", 5 * GIB)


def test_a_reservation_checks_its_arguments(tmp_path: Path) -> None:
    app = node(tmp_path, "arguments", capacity=capacity(card(16)))
    reserve = app.network.api.capacity.try_reserve
    with pytest.raises(ValueError, match="card_id needs gpu_memory_bytes"):
        reserve(cpus=1, card_id="a")
    with pytest.raises(ValueError, match="gpu must be 0 or 1"):
        reserve(gpu=2, gpu_memory_bytes=1)
    with pytest.raises(ValueError, match="number of bytes"):
        reserve(gpu_memory_bytes=1).loaded(gpu_memory_bytes=-1)
    with pytest.raises(RuntimeError, match=r"Network\(capacity="):
        node(tmp_path, "without").network.api.capacity.try_reserve(cpus=1)


# ---- jobs of this node


async def test_a_local_job_knows_its_card_and_tells_when_its_memory_is_in_use(
    tmp_path: Path,
) -> None:
    app = node(
        tmp_path, "jobs", capacity=capacity(lambda: (card(MODEL.get("free", 16)),), gpu_slots=2)
    )
    async with build_lifespan_context(app)(app.app):
        submit = app.astack(CardProbe).submit_local
        with pytest.raises(StackemicError, match="gpu must be 0 or 1"):
            await submit(name="bad", requirements={"gpu": 2})
        job_id = (await submit(name="one"))["job_id"]
        await eventually(lambda: app.jobs.get(job_id).state == "succeeded", timeout=15)

        assert RAN == [("local", "a")]
        assert FREE == {"loading": 8 * GIB, "loaded": 8 * GIB}
        await eventually(lambda: app.network.ledger._entries == {})
    app.database_runtime.engine.dispose()


# ---- worker processes


def _worker(main: Any, worker: Any) -> MainRelay:
    """Connect two copies of one network; the frames pass through the codec of the line."""

    replies: dict[int, Future[Any]] = {}
    codec = WorkerCodec(main.app)
    line = SimpleNamespace(
        reply=lambda request_id, value=None, *, error=None: (
            replies[request_id].set_result(codec.decode(codec.encode(value)))
            if error is None
            else replies[request_id].set_exception(error)
        )
    )
    relay = MainRelay(SimpleNamespace(network=main), None, line)
    ids = itertools.count()

    def ask(operation: str, *args: Any) -> Future[Any]:
        request_id = next(ids)
        replies[request_id] = Future()
        relay.handle("request", codec.decode(codec.encode((request_id, operation, args))))
        return replies[request_id]

    worker.relay_to(
        lambda operation, *args: relay.handle(
            "notify", codec.decode(codec.encode((operation, args)))
        ),
        ask,
    )
    return relay


def test_workers_and_threads_share_the_limit_of_a_card(tmp_path: Path) -> None:
    for name in ("main", "worker"):
        (tmp_path / name).mkdir()
    main = node(tmp_path / "main", "main", capacity=capacity(card(16))).network
    worker = node(tmp_path / "worker", "worker", capacity=capacity(card(16))).network
    relay = _worker(main, worker)

    def take(index: int) -> Any:
        side = worker if index % 2 else main
        return side.api.capacity.try_reserve(gpu_memory_bytes=3 * GIB)

    with ThreadPoolExecutor(16) as pool:
        answers = list(pool.map(take, range(32)))

    held = [answer for answer in answers if answer]
    assert len(held) == 5
    assert {answer.card_id for answer in held} == {"a"}
    assert worker.ledger._entries == {}
    assert all(a.reason == "not enough graphics memory" for a in answers if not a)
    relay.close()
    remaining = [answer for answer in held if answer._runtime is main]
    assert len(main.ledger._entries) == len(remaining)


_APP = textwrap.dedent(
    """
    import os
    from pathlib import Path

    from stackemic import POST, BaseModel, Stack, Stackemic
    from stackemic.access import Access
    from stackemic.adapters.starlette import StarletteAdapter
    from stackemic.databases import SQLite
    from stackemic.mesh import (
        GraphicsCard, LocalNetwork, LocalTransport, Network, NodeCapacity, ResourceSample
    )

    HERE = Path(__file__).parent
    GIB = 1024**3
    HELD = []


    class Model(Stack(BaseModel)):
        __tablename__ = "models"

        name: str

        @POST("load")
        def load(self) -> dict:
            held = self.network.capacity.try_reserve(gpu_memory_bytes=3 * GIB)
            if not held:
                return {"reason": held.reason, "pid": os.getpid()}
            HELD.append(held)
            held.loaded()
            return {"card": held.card_id, "pid": os.getpid()}

        @POST("crash")
        def crash(self) -> dict:
            os._exit(1)


    api = Stackemic(
        "card-workers",
        stacks=[Model],
        adapters=[StarletteAdapter()],
        database=SQLite(str(HERE / "app.db")),
        mode="dev",
        prefix="/api",
        project_root=HERE,
        policy_defaults={"auth": {"enabled": False}},
        schema_management={"mode": "bootstrap"},
        access=Access(permissions=("client",)),
        network=Network(
            transport=LocalTransport(LocalNetwork()),
            roles=("client",),
            capacity=NodeCapacity(
                sample=ResourceSample,
                card_readers=(lambda: [GraphicsCard("a", total_bytes=16 * GIB)],),
            ),
        ),
    )
    """
)

_WORKERS = textwrap.dedent(
    """
    from app import api

    api.workers.pool("models", endpoints=["Model.*"], processes=2)
    """
)


@asynccontextmanager
async def _serve(directory: Path) -> AsyncIterator[tuple[Any, httpx.AsyncClient]]:
    api = importlib.import_module("app").api
    async with application_lifespan_for(api).lifespan(api.app):
        load_worker_pools(api)
        await api.workers.start()
        try:
            transport = httpx.ASGITransport(app=api.app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://probe") as client:
                yield api, client
        finally:
            await api.workers.stop()


async def test_worker_processes_share_the_limit_and_free_it_when_they_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "app.py").write_text(_APP, encoding="utf-8")
    (tmp_path / "workers.py").write_text(_WORKERS, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "app", raising=False)
    try:
        async with _serve(tmp_path) as (api, client):
            answers = [
                response.json()
                for response in await asyncio.gather(
                    *(client.post("/api/models/load") for _ in range(12))
                )
            ]
            assert [answer.get("card") for answer in answers].count("a") == 5
            assert {answer.get("reason") for answer in answers} == {
                None,
                "not enough graphics memory",
            }
            assert os.getpid() not in {answer["pid"] for answer in answers}
            entries = api.network.ledger._entries
            assert len(entries) == 5
            for _ in range(8):
                await client.post("/api/models/crash")
                if not entries:
                    break
            await eventually(lambda: entries == {})
    finally:
        sys.modules.pop("app", None)
