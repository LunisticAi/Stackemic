"""The decision of one runner and the built-in strategies, without a network."""

from __future__ import annotations

import math
from dataclasses import replace
from typing import Any

import pytest
from stackemic.mesh.admission import JobOffer
from stackemic.mesh.config import NodeView
from stackemic.mesh.resources import GraphicsCard, NodeResources
from stackemic.mesh.routing import (
    Decision,
    calm_only,
    decide,
    first_free,
    most_room,
    origin_first,
    place,
)

ROOM = NodeResources(
    slots_free=2,
    cpus_total=8.0,
    cpus_free=4.0,
    memory_total_bytes=100,
    memory_free_bytes=80,
    gpu_slots_free=1,
    calm=True,
)


def cards(*sizes: tuple[int | None, int], **more: Any) -> NodeResources:
    return replace(
        ROOM,
        cards=tuple(
            GraphicsCard(f"c{index}", total_bytes=total, free_bytes=free, **more)
            for index, (free, total) in enumerate(sizes)
        ),
    )


def view(node_id: str = "b", **changes: Any) -> NodeView:
    values: dict[str, Any] = {
        "node_id": node_id,
        "application": "app",
        "permissions": (),
        "labels": ("linux",),
        "state": "alive",
        "path": "local",
        "rtt_ms": 1,
        "advertised": {},
        "last_seen_at": None,
        "queues": ("gpu",),
        "resources": ROOM,
    }
    return NodeView(**{**values, **changes})


def offer(**requirements: Any) -> JobOffer:
    return JobOffer("origin", "d1", "op", "gpu", requirements, 0.0)


def room(free: float) -> NodeResources:
    return replace(ROOM, cpus_free=free, memory_free_bytes=100)


def choose(strategy: Any, own: float, *others: float, waited: bool = False) -> Decision:
    return decide(
        strategy,
        offer(),
        view("a", state="self", resources=room(own)),
        [view(f"b{index}", resources=room(free)) for index, free in enumerate(others)],
        application="app",
        waited=waited,
    )


def test_a_strategy_that_refuses_the_own_node_refuses_the_job() -> None:
    assert choose(lambda job, node: None, 8, 8, waited=True) is Decision.REFUSE


@pytest.mark.parametrize("answer", [math.nan, math.inf, True, "high"])
def test_a_strategy_without_a_finite_number_refuses(answer: Any) -> None:
    assert choose(lambda job, node: answer, 8) is Decision.REFUSE


def test_a_strategy_that_raises_refuses() -> None:
    def broken(job: JobOffer, node: NodeView) -> float:
        raise RuntimeError("broken")

    assert choose(broken, 8) is Decision.REFUSE


def test_a_job_that_waited_is_taken() -> None:
    assert choose(most_room, 1, 8, waited=True) is Decision.TAKE


def test_a_clearly_better_rival_makes_the_runner_wait() -> None:
    assert choose(most_room, 4, 8) is Decision.WAIT


@pytest.mark.parametrize("others", [(), (4.0,), (4.9,), (1.0,)])
def test_without_a_clearly_better_rival_the_runner_takes_the_job(others: tuple) -> None:
    assert choose(most_room, 4, *others) is Decision.TAKE


def test_a_job_pinned_to_a_node_skips_the_strategy() -> None:
    pinned = replace(offer(), queue="node:a")
    own = view("a", state="self")

    assert decide(lambda j, n: None, pinned, own, [], application="app", waited=False) is (
        Decision.TAKE
    )


@pytest.mark.parametrize(
    "changes,requirements,reason",
    [
        ({"state": "dead", "application": "x"}, {}, "is offline"),
        ({"state": "suspect"}, {}, "is offline"),
        ({"application": "x"}, {}, "runs another application"),
        ({"resources": NodeResources()}, {}, "publishes no capacity"),
        ({"queues": ()}, {}, "does not pull the queue gpu"),
        ({}, {"labels": ["mac"]}, "lacks the label mac"),
        ({"resources": replace(ROOM, slots_free=0)}, {}, "has no free job slot"),
        ({"resources": replace(ROOM, cpus_free=3.0)}, {"cpus": 4}, "has not enough CPU"),
        ({}, {"memory_bytes": 81}, "has not enough memory"),
        ({}, {"gpu": 2}, "has no free GPU slot"),
        ({}, {"gpu_memory_bytes": 1}, "has not enough graphics memory"),
        ({"resources": cards()}, {"gpu_memory_bytes": 1}, "has not enough graphics memory"),
        (
            {"resources": cards((8, 24), (8, 24))},
            {"gpu_memory_bytes": 12},
            "has not enough graphics memory",
        ),
        (
            {"resources": cards((None, 24))},
            {"gpu_memory_bytes": 1},
            "has not enough graphics memory",
        ),
        ({"resources": cards((12, 24))}, {"gpu_memory_bytes": 12}, "fits"),
        ({}, {}, "fits"),
    ],
)
def test_place_names_the_first_reason(
    changes: dict[str, Any], requirements: dict[str, Any], reason: str
) -> None:
    placement = place(first_free, offer(**requirements), view(**changes), application="app")

    assert placement.reason == reason
    assert placement.fits is (reason == "fits")
    assert placement.score == (0.0 if reason == "fits" else None)


def test_place_reports_a_strategy_refusal() -> None:
    placement = place(lambda j, n: None, offer(), view(), application="app")

    assert placement.reason == "is refused by the strategy"


def test_first_free_scores_every_node_the_same() -> None:
    assert first_free(offer(), view()) == 0.0


@pytest.mark.parametrize(
    "resources,score",
    [
        (ROOM, 0.5),
        (replace(ROOM, memory_free_bytes=10), 0.1),
        (replace(ROOM, cpus_free=None), 0.8),
        (NodeResources(), 0.5),
    ],
)
def test_most_room_is_the_smaller_known_share(resources: NodeResources, score: float) -> None:
    assert most_room(offer(), view(resources=resources)) == pytest.approx(score)


@pytest.mark.parametrize("calm,score", [(True, 0.5), (False, None), (None, None)])
def test_calm_only_needs_a_calm_node(calm: bool | None, score: float | None) -> None:
    assert calm_only(offer(), view(resources=replace(ROOM, calm=calm))) == score


def test_origin_first_prefers_the_origin() -> None:
    assert origin_first(offer(), view("origin")) == pytest.approx(2.5)
    assert origin_first(offer(), view("b")) == pytest.approx(0.5)


def test_the_room_of_a_card_counts_only_for_a_job_that_asks_for_it() -> None:
    node = view(resources=cards((2, 10)))

    assert most_room(offer(), node) == 0.5
    assert most_room(offer(gpu_memory_bytes=2), node) == 0.2


def test_the_room_of_a_card_that_does_not_fit_does_not_count() -> None:
    node = view(resources=cards((8, 8), (6, 24), (10, 40)))

    assert most_room(offer(gpu_memory_bytes=9), node) == 0.25
    assert most_room(offer(gpu_memory_bytes=11), node) == 0.0


def test_a_shared_card_needs_the_machine_memory_for_both_amounts() -> None:
    node = view(resources=cards((80, 100), shared_memory=True))  # 80 bytes of memory are free

    def reason(**requirements: int) -> str:
        return place(first_free, offer(**requirements), node, application="app").reason

    assert reason(gpu_memory_bytes=50, memory_bytes=30) == "fits"
    assert reason(gpu_memory_bytes=50, memory_bytes=31) == "has not enough graphics memory"
