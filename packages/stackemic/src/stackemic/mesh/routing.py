"""Which node takes a routed job: the strategies and the decision of one runner. Pure functions."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Iterable

from .admission import JobOffer
from .config import NodeView
from .resources import JobDemand, NodeResources, dedicated_first

logger = logging.getLogger("stackemic.network.routing")

#: Scores one node for a job. ``None`` refuses the node; otherwise the highest score is best.
RoutingStrategy = Callable[[JobOffer, NodeView], "float | None"]

#: A runner waits for a node whose score is higher by more than this share of the larger score.
WAIT_MARGIN = 0.2
#: The score of ``most_room`` when a node publishes neither share.
UNKNOWN_ROOM = 0.5
#: What ``origin_first`` adds for the origin: more than any difference of ``most_room``.
ORIGIN_BONUS = 2.0


class Decision(Enum):
    TAKE = "take"
    REFUSE = "refuse"
    WAIT = "wait"


@dataclass(frozen=True)
class Placement:
    """One node as a place for a job: ``reason`` is ``"fits"``, or the first reason why not."""

    node_id: str
    fits: bool
    score: float | None
    reason: str


def _demand(offer: JobOffer) -> JobDemand | None:
    """The demand of the job, or ``None`` when a value is not valid."""

    try:
        return JobDemand.of(offer.requirements)
    except ValueError:
        return None


def first_free(offer: JobOffer, node: NodeView) -> float | None:
    """Every runner takes what it is offered."""

    return 0.0


def most_room(offer: JobOffer, node: NodeView) -> float | None:
    """The smallest of the free CPU share, the free memory share, and, for a job that asks for
    graphics memory, the free share of the best card that fits; from 0 to 1."""

    resources = node.resources
    shares = [
        free / total
        for free, total in (
            (resources.cpus_free, resources.cpus_total),
            (resources.memory_free_bytes, resources.memory_total_bytes),
        )
        if free is not None and total
    ]
    demand = _demand(offer)
    if demand is not None and demand.gpu_memory_bytes:
        cards = [
            (card.free_bytes or 0) / card.total_bytes
            for card in dedicated_first(resources.fitting_cards(demand))
            if card.total_bytes
        ]
        shares.append(max(cards, default=0.0))
    return min(shares) if shares else UNKNOWN_ROOM


def calm_only(offer: JobOffer, node: NodeView) -> float | None:
    """Only a calm node takes the job; the one with the most room is best."""

    return most_room(offer, node) if node.resources.calm is True else None


def origin_first(offer: JobOffer, node: NodeView) -> float | None:
    """The origin of the job when it can run it, else the node with the most room."""

    room = most_room(offer, node)
    assert room is not None
    return room + ORIGIN_BONUS if node.node_id == offer.origin_node else room


def _score(strategy: RoutingStrategy, offer: JobOffer, node: NodeView) -> float | None:
    """The score of ``node``; a strategy that fails or returns no finite number refuses it."""

    try:
        value = strategy(offer, node)
        if value is None or isinstance(value, bool) or not math.isfinite(value):
            return None
        return float(value)
    except Exception:
        logger.exception("routing strategy failed for %s", offer.operation)
        return None


def _missing(offer: JobOffer, node: NodeView, application: str) -> str | None:
    """The first fact that keeps ``node`` from the job; an unknown fact counts as missing."""

    if node.state not in ("self", "connected", "alive"):
        return "is offline"
    if node.application != application:
        return "runs another application"
    resources = node.resources
    if resources == NodeResources():
        return "publishes no capacity"
    queue = offer.queue
    # An endpoint that is not a job has no queue.
    if queue and queue != f"node:{node.node_id}" and queue not in node.queues:
        return f"does not pull the queue {queue}"
    for label in offer.requirements.get("labels", ()):
        if label not in node.labels:
            return f"lacks the label {label}"
    if not resources.slots_free:
        return "has no free job slot"
    demand = _demand(offer)
    if demand is None:
        return "has not enough CPU"
    free, total = resources.cpus_free, resources.cpus_total
    # A node that is at least half free takes a job that asks for more CPUs than it has free.
    if demand.cpus and (free is None or total is None or (demand.cpus > free and free < total / 2)):
        return "has not enough CPU"
    if demand.memory_bytes and (resources.memory_free_bytes or 0) < demand.memory_bytes:
        return "has not enough memory"
    if demand.gpu and (resources.gpu_slots_free or 0) < demand.gpu:
        return "has no free GPU slot"
    if demand.gpu_vendor and resources.cards and not any(map(demand.accepts, resources.cards)):
        return f"has no graphics card of {demand.gpu_vendor}"
    if demand.gpu_memory_bytes and not resources.fitting_cards(demand):
        return "has not enough graphics memory"
    return None


def place(
    strategy: RoutingStrategy, offer: JobOffer, node: NodeView, *, application: str
) -> Placement:
    reason = _missing(offer, node, application)
    score = None if reason else _score(strategy, offer, node)
    if score is None:
        return Placement(node.node_id, False, None, reason or "is refused by the strategy")
    return Placement(node.node_id, True, score, "fits")


def decide(
    strategy: RoutingStrategy,
    offer: JobOffer,
    own: NodeView,
    others: Iterable[NodeView],
    *,
    application: str,
    waited: bool,
) -> Decision:
    """Take the job, refuse it, or leave it once for a node with a clearly higher score."""

    if offer.queue.startswith("node:"):
        return Decision.TAKE
    mine = _score(strategy, offer, own)
    if mine is None:
        return Decision.REFUSE
    if waited:
        return Decision.TAKE
    scores = [
        placement.score
        for node in others
        if node.node_id != own.node_id
        for placement in (place(strategy, offer, node, application=application),)
        if placement.score is not None
    ]
    if scores:
        best = max(scores)
        if best - mine > WAIT_MARGIN * max(abs(best), abs(mine)):
            return Decision.WAIT
    return Decision.TAKE


__all__ = [
    "Decision",
    "Placement",
    "RoutingStrategy",
    "calm_only",
    "decide",
    "first_free",
    "most_room",
    "origin_first",
    "place",
]
