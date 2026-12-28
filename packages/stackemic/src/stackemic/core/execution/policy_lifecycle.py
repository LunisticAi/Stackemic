"""Policy lifecycle context and phase helpers."""

from __future__ import annotations

from typing import Any, Dict, Optional

from stackemic.core.contracts.config import RouteSpec

from .context import RequestContext
from .policies.contracts import PolicyContext


def _build_policy_context(
    spec: RouteSpec,
    context: RequestContext,
    *,
    result: Any = None,
    error: Optional[Exception] = None,
) -> PolicyContext:
    return PolicyContext(
        request=context.request,
        ownership=context.ownership,
        session=context.session,
        route_spec=spec,
        payload=context.payload,
        response_headers=context.response_headers,
        result=result,
        error=error,
        policy_overrides=dict(context.policy_overrides),
        lifecycle_state=context.policy_lifecycle_state,
    )


def run_pre_policies(spec: RouteSpec, context: RequestContext) -> Dict[str, str]:
    """
    Run pre-execution policies.

    Returns accumulated response headers produced by policies.
    """
    if context.policy_engine is None:
        return {}

    policy_context = _build_policy_context(spec, context)
    headers = context.policy_engine.run_before(policy_context)
    context.response_headers.update(headers)
    return headers


async def run_pre_policies_async(spec: RouteSpec, context: RequestContext) -> Dict[str, str]:
    if context.policy_engine is None:
        return {}

    policy_context = _build_policy_context(spec, context)
    headers = await context.policy_engine.run_before_async(policy_context)
    context.response_headers.update(headers)
    return headers


def run_post_policies(spec: RouteSpec, context: RequestContext, result: Any) -> Dict[str, str]:
    """Run post-execution policies."""
    if context.policy_engine is None:
        return {}

    policy_context = _build_policy_context(spec, context, result=result)
    headers = context.policy_engine.run_after(policy_context)
    context.response_headers.update(headers)
    return headers


async def run_post_policies_async(
    spec: RouteSpec,
    context: RequestContext,
    result: Any,
) -> Dict[str, str]:
    if context.policy_engine is None:
        return {}

    policy_context = _build_policy_context(spec, context, result=result)
    headers = await context.policy_engine.run_after_async(policy_context)
    context.response_headers.update(headers)
    return headers


def run_error_policies(
    spec: RouteSpec, context: RequestContext, error: Exception
) -> Dict[str, str]:
    """Run error policies."""
    if context.policy_engine is None:
        return {}

    policy_context = _build_policy_context(spec, context, error=error)
    headers = context.policy_engine.run_error(policy_context)
    context.response_headers.update(headers)
    return headers


async def run_error_policies_async(
    spec: RouteSpec,
    context: RequestContext,
    error: Exception,
) -> Dict[str, str]:
    if context.policy_engine is None:
        return {}

    policy_context = _build_policy_context(spec, context, error=error)
    headers = await context.policy_engine.run_error_async(policy_context)
    context.response_headers.update(headers)
    return headers


def finalize_policies(spec: RouteSpec, context: RequestContext) -> None:
    if context.policy_engine is None:
        return
    context.policy_engine.run_finalize(_build_policy_context(spec, context))


async def finalize_policies_async(spec: RouteSpec, context: RequestContext) -> None:
    if context.policy_engine is None:
        return
    await context.policy_engine.run_finalize_async(_build_policy_context(spec, context))
