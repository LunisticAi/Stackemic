"""The capacity data types: validation, the wire form, and the demand of a job."""

from __future__ import annotations

import math
from typing import Any

import pytest
from stackemic.mesh.admission import validate_requirements
from stackemic.mesh.errors import NetworkConfigError
from stackemic.mesh.resources import (
    MAX_CARDS,
    GraphicsCard,
    JobDemand,
    NodeCapacity,
    NodeResources,
)

FULL = NodeResources(
    slots_free=2,
    cpus_total=8.0,
    cpus_free=4.0,
    memory_total_bytes=1024,
    memory_free_bytes=512,
    gpu_slots_free=1,
    disk_total_bytes=4096,
    disk_free_bytes=2048,
    cpu_waiting=3.0,
    memory_waiting=0.0,
    on_battery=False,
    metered=True,
    calm=True,
    cards=(GraphicsCard("GPU-1", "RTX", "nvidia", 16, 9), GraphicsCard("GPU-2")),
)


def test_resources_round_trip_through_the_wire_form() -> None:
    assert NodeResources.from_wire(FULL.to_wire()) == FULL
    assert NodeResources().to_wire() == {}
    assert NodeResources.from_wire({}) == NodeResources()


@pytest.mark.parametrize("value", [None, 3, "text", [1]])
def test_a_wire_value_that_is_not_a_mapping_gives_unknown_resources(value: Any) -> None:
    assert NodeResources.from_wire(value) == NodeResources()


@pytest.mark.parametrize(
    "field,value",
    [
        ("cpus_total", math.nan),
        ("cpus_total", math.inf),
        ("cpus_total", -1),
        ("cpus_total", 4097),
        ("cpus_total", True),
        ("cpus_total", "8"),
        ("memory_total_bytes", 2**50 + 1),
        ("memory_total_bytes", 1.5),
        ("slots_free", 1025),
        ("slots_free", -1),
        ("gpu_slots_free", 10**400),
        ("cpu_waiting", 101),
        ("on_battery", 1),
        ("calm", "yes"),
        ("cards", {"id": "GPU-1"}),
        ("cards", [{"id": f"GPU-{index}"} for index in range(MAX_CARDS + 1)]),
    ],
)
def test_a_bad_value_becomes_unknown_for_that_field_only(field: str, value: Any) -> None:
    wire = {**FULL.to_wire(), field: value}

    read = NodeResources.from_wire(wire)

    assert getattr(read, field) is None
    expected = {key: item for key, item in FULL.to_wire().items() if key != field}
    assert {key: item for key, item in read.to_wire().items()} == expected


def test_a_free_value_above_its_total_becomes_the_total() -> None:
    read = NodeResources.from_wire(
        {
            "cpus_total": 4,
            "cpus_free": 9,
            "memory_total_bytes": 10,
            "memory_free_bytes": 99,
            "disk_total_bytes": 20,
            "disk_free_bytes": 99,
        }
    )

    assert (read.cpus_free, read.memory_free_bytes, read.disk_free_bytes) == (4.0, 10, 20)


def test_a_node_that_does_not_send_its_disk_size_has_an_unknown_one() -> None:
    read = NodeResources.from_wire({"disk_free_bytes": 5})

    assert (read.disk_total_bytes, read.disk_free_bytes) == (None, 5)


def test_a_demand_can_name_the_vendor_of_its_card() -> None:
    demand = JobDemand.of({"gpu_memory_bytes": 4, "gpu_vendor": "NVIDIA"})
    node = NodeResources(
        cards=(
            GraphicsCard("a", vendor="amd", free_bytes=9),
            GraphicsCard("n", vendor="nvidia", free_bytes=9),
            GraphicsCard("u", free_bytes=9),
        )
    )

    assert demand.gpu_vendor == "nvidia"
    assert [card.id for card in node.fitting_cards(demand)] == ["n"]
    assert len(node.fitting_cards(JobDemand(gpu_memory_bytes=4))) == 3


@pytest.mark.parametrize(
    "requirements",
    [
        {"gpu_vendor": "nvidia"},
        {"gpu_memory_bytes": 4, "gpu_vendor": ""},
        {"gpu_memory_bytes": 4, "gpu_vendor": 3},
        {"gpu_memory_bytes": 4, "gpu_vendor": "x" * 65},
    ],
)
def test_a_vendor_needs_a_name_and_graphics_memory(requirements: Any) -> None:
    with pytest.raises(ValueError, match="gpu_vendor"):
        validate_requirements(requirements)


@pytest.mark.parametrize(
    "sent,read",
    [
        ({"id": "a", "name": "n" * 65}, GraphicsCard("a", shared_memory=None)),
        ({"id": "a", "name": "\x1b[31m"}, GraphicsCard("a", shared_memory=None)),
        (
            {"id": "a", "total_bytes": 8, "free_bytes": -1, "shared_memory": True},
            GraphicsCard("a", total_bytes=8, shared_memory=True),
        ),
        (
            {"id": "a", "total_bytes": 8, "free_bytes": 9, "shared_memory": False},
            GraphicsCard("a", total_bytes=8, free_bytes=8),
        ),
        ({"id": 3, "free_bytes": 9}, None),
        ("a", None),
    ],
)
def test_a_bad_value_of_a_card_is_unknown(sent: Any, read: GraphicsCard | None) -> None:
    expected = () if read is None else (read,)

    assert NodeResources.from_wire({"cards": [sent, sent]}).cards == expected


def test_a_node_without_a_card_differs_from_one_that_does_not_tell() -> None:
    assert NodeResources(cards=()).to_wire() == {"cards": []}
    assert NodeResources.from_wire({"cards": []}).cards == ()
    assert NodeResources.from_wire({"slots_free": 1}).cards is None


def test_the_demand_of_a_job_reads_its_keys() -> None:
    demand = JobDemand.of({"cpus": 2, "memory_bytes": 5, "gpu": 2, "labels": ["x"]})

    assert demand == JobDemand(cpus=2.0, memory_bytes=5, gpu=2)
    assert JobDemand.of({"gpu_memory_bytes": 7, "gpu": True}) == JobDemand(
        gpu=1, gpu_memory_bytes=7
    )
    assert JobDemand.of({}) == JobDemand()


@pytest.mark.parametrize("flag,slots", [(True, 1), (False, 0)])
def test_a_boolean_gpu_requirement_is_one_slot_or_none(flag: bool, slots: int) -> None:
    requirements = {"gpu": flag}

    assert JobDemand.of(requirements).gpu == slots
    assert validate_requirements(requirements)["gpu"] is flag


@pytest.mark.parametrize(
    "requirements",
    [
        {"cpus": -1},
        {"cpus": True},
        {"cpus": "2"},
        {"cpus": 4097},
        {"memory_bytes": 1.5},
        {"memory_bytes": -1},
        {"memory_bytes": None},
        {"gpu": 1025},
        {"gpu": 0.5},
        {"gpu": "a100"},
        {"gpu_memory_bytes": 0.5},
        {"gpu_memory_bytes": -1},
        {"gpu_memory_bytes": 1, "gpu": 2},
    ],
)
def test_an_invalid_demand_is_refused_at_enqueue(requirements: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=next(iter(requirements))):
        validate_requirements(requirements)


@pytest.mark.parametrize(
    "options",
    [
        {"max_cpus": 0},
        {"max_cpus": math.nan},
        {"max_memory_bytes": 0},
        {"gpu_slots": -1},
        {"calm_load": 2},
        {"calm_seconds": -1},
        {"sample": 3},
        {"max_gpu_memory_bytes": 0},
        {"max_gpu_memory_bytes": {"GPU-1": 1.5}},
        {"card_readers": (3,)},
        {"card_interval_seconds": 0},
    ],
)
def test_an_invalid_capacity_is_a_configuration_error(options: dict[str, Any]) -> None:
    with pytest.raises(NetworkConfigError, match=next(iter(options))):
        NodeCapacity(**options)
